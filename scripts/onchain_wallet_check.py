"""
Check managed wallets against real contracts: USDC, WETH and the Uniswap router.

Everything runs on a local copy (fork) of Base mainnet, so no real money is used. An agent
that holds only a token pays another company's x402 API, transfers, and swaps; then attacks.

    python scripts/onchain_wallet_check.py     # ANVIL=/path/to/anvil if it is not on PATH
"""

import asyncio
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent.parent), str(Path(__file__).parent)]

import httpx
import uvicorn
from cryptography.fernet import Fernet
from eth_abi import encode
from eth_account import Account
from onchain_check import (
    ROOT,
    Chain,
    check,
    facilitator_app,
    failures,
    free_port,
    until,
    wait_for,
)
from x402.mechanisms.evm import FacilitatorWeb3Signer

from payment_gateway.managed import ManagedWallet, PaymentDenied
from wallet.chain import USDC, WETH, transfer_data

NETWORK = "eip155:8453"
USDC = USDC[NETWORK]
ROUTER = "0x2626664c2603336E57B271c5C0b26F421741e481"  # Uniswap SwapRouter02
FORK_URL = os.getenv("BASE_FORK_URL", "https://mainnet.base.org")
KEY = {"X-API-Key": "check"}


def swap(token_in, token_out, recipient, amount, minimum=0) -> str:
    """exactInputSingle on the 0.05% pool."""
    kind = "(address,address,uint24,address,uint256,uint256,uint160)"
    args = encode([kind], [(token_in, token_out, 500, recipient, amount, minimum, 0)])
    return "0x04e45aaf" + args.hex()


def approve(spender, units) -> str:
    return "0x095ea7b3" + encode(["address", "uint256"], [spender, units]).hex()


async def denied(call, word) -> tuple[bool, str]:
    try:
        return False, f"allowed: {await call}"
    except PaymentDenied as e:
        return word in str(e), str(e)[:110]


async def scenarios(api, chain, url, shop_url, shop, export):
    async def agent(usdc=100, eth=1, **settings):
        body = {
            "name": "check", "daily_cap": 50, "max_per_tx": 5, "recipients": [shop],
            "contracts": {ROUTER: "swap"}, **settings,
        }
        made = (await api.post("/dashboard/wallets", json=body, headers=KEY)).json()
        chain.fund(made["address"], usdc * 10**6)
        chain.rpc("anvil_setBalance", made["address"], hex(int(eth * 10**18)))
        return await asyncio.to_thread(ManagedWallet, url, made["token"])

    async def books(wallet):
        found = await api.get("/dashboard/transactions",
                              params={"agent": wallet.address, "limit": 50}, headers=KEY)
        return found.json()

    a = await agent()
    r = await a.call_api(f"{shop_url}/api/market-data")
    check("pays another company's x402 API",
          r["status_code"] == 200 and chain.balance(shop) == 1000, r["error"] or "$0.001")
    await until(lambda: False, 4)
    [row] = await books(a)
    check("that payment is found on chain and booked as settled",
          row["status"] == "settled", row["status"])

    r = await a.transfer(shop, "1.25")
    check("USDC transfer arrives", r["status"] == "settled" and chain.balance(shop) == 1_251_000)
    thief = Account.create().address
    check("transfer to a stranger: refused", *await denied(
        a.transfer(thief, "1"), "recipient_not_allowed"))
    check("same transfer hidden in raw call data: refused", *await denied(
        a.transaction(USDC, transfer_data(thief, 10**6)), "recipient_not_allowed"))

    before = chain.balance(a.address)
    wei = 10**15  # 0.001 ETH
    r = await a.transaction(ROUTER, swap(WETH, USDC, a.address, wei), wei)
    got = (chain.balance(a.address) - before) / 1e6
    check("ETH to USDC on Uniswap", r["status"] == "settled" and got > 0.5, f"got ${got:.2f}")

    check("swap that pays out to a thief: refused", *await denied(
        a.transaction(ROUTER, swap(WETH, USDC, thief, wei), wei), "bad_swap"))
    check("unlimited approval: refused", *await denied(
        a.transaction(USDC, approve(ROUTER, 2**256 - 1)), "approval_too_large"))
    check("approval for a thief: refused", *await denied(
        a.transaction(USDC, approve(thief, 1)), "spender_not_allowed"))
    r = await a.transaction(USDC, approve(ROUTER, 2 * 10**6))
    r2 = await a.transaction(ROUTER, swap(USDC, WETH, a.address, 2 * 10**6))
    check("small approval, then USDC to WETH", (r["status"], r2["status"]) == ("settled",) * 2)
    check("swap over the limit: refused", *await denied(
        a.transaction(ROUTER, swap(WETH, USDC, a.address, 10**17), 10**17),
        "max_per_transaction"))
    check("thief has nothing", chain.balance(thief) == 0)

    b = await agent(daily_cap=4.5)
    start = chain.balance(shop)
    results = await asyncio.gather(
        *[b.transfer(shop, "1") for _ in range(12)], return_exceptions=True)
    paid = sum(isinstance(r, dict) and r["status"] == "settled" for r in results)
    check("cap of 4 transfers, 12 in parallel: 4 paid on chain",
          paid == 4 and chain.balance(shop) - start == 4 * 10**6, f"{paid} accepted")
    results = await asyncio.gather(
        *[a.transfer(shop, "1", request_id="invoice-7") for _ in range(4)])
    check("one invoice sent 4 times: paid once",
          chain.balance(shop) - start == 5 * 10**6 and len({r["tx_hash"] for r in results}) == 1)

    before = len(await books(a))
    await until(lambda: False, 3)
    listed = {x["address"]: x for x in
              (await api.get("/dashboard/agents", headers=KEY)).json()}
    check("the chain watcher raises no false alarm",
          len(await books(a)) == before and listed[a.address]["status"] == "active")

    key = export(b.address)
    leaked = Account.from_key(key)
    check("the operator can recover the wallet's key", leaked.address == b.address)
    chain.send_as(b.address, chain.usdc.functions.transfer(thief, 3 * 10**6))

    async def frozen():
        agents = (await api.get("/dashboard/agents", headers=KEY)).json()
        return next(x["status"] for x in agents if x["address"] == b.address) == "frozen"

    for _ in range(40):
        if await frozen():
            break
        await asyncio.sleep(0.3)
    chain.rpc("anvil_mine", hex(12))  # the watcher waits for 10 confirmations
    for _ in range(40):
        outside = [x for x in await books(b) if x["method"] == "OUTSIDE"]
        if outside:
            break
        await asyncio.sleep(0.3)
    check("spending with a leaked key: seen, booked, agent frozen",
          await frozen() and [x["amount_usd"] for x in outside] == [3.0])
    check("frozen agent can do nothing more", *await denied(
        b.transfer(shop, "0.1"), "403"))


def main():
    chain_port, fac_port, api_port, shop_port = (free_port() for _ in range(4))
    shop = Account.create().address
    with tempfile.TemporaryDirectory() as tmp:
        procs = [subprocess.Popen(
            [os.getenv("ANVIL", "anvil"), "--fork-url", FORK_URL, "--port", str(chain_port),
             "--silent", "--compute-units-per-second", "100"])]
        try:
            node = f"http://127.0.0.1:{chain_port}"
            chain = Chain(node, USDC)
            wait_for(chain.w3.is_connected, "anvil")
            print(f"Copied Base at block {chain.w3.eth.block_number}")
            # Move past the copied blocks: reading their logs would go to the public node
            chain.rpc("anvil_mine", hex(12))
            key = Account.create()
            chain.rpc("anvil_setBalance", key.address, hex(10**18))
            server = uvicorn.Server(uvicorn.Config(
                facilitator_app(FacilitatorWeb3Signer(key.key.hex(), node), [], NETWORK),
                port=fac_port, log_level="error"))
            threading.Thread(target=server.run, daemon=True).start()
            wait_for(lambda: server.started, "facilitator")

            env = {
                **os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{tmp}/check.db",
                "FACILITATOR_URL": f"http://127.0.0.1:{fac_port}", "NETWORK": NETWORK,
                "SERVER_EVM_ADDRESS": shop, "TESTNET_MODE": "false",
                "PAYGUARD_API_KEY": "check", "RATE_LIMIT_PER_MINUTE": "0",
                "PAYMENT_RPC_URL": node, "BASE_RPC_URL": node, "LLM_API_URL": "",
                "RECONCILE_INTERVAL_SECONDS": "1",
                "WALLET_MASTER_KEY": Fernet.generate_key().decode(),
            }
            for target, port, flags, extra in [
                ("main:app", api_port, [], {}),
                ("payment_gateway.server:create_x402_app", shop_port, ["--factory"],
                 {"DATABASE_URL": f"sqlite+aiosqlite:///{tmp}/shop.db"}),
            ]:
                procs.append(subprocess.Popen(
                    [sys.executable, "-m", "uvicorn", target, "--port", str(port),
                     "--log-level", "warning", *flags], cwd=ROOT, env={**env, **extra}))
            url, shop_url = (f"http://127.0.0.1:{p}" for p in (api_port, shop_port))
            for name, u in (("PayGuard", url), ("the shop", shop_url)):
                wait_for(lambda u=u: httpx.get(f"{u}/health").status_code == 200, name)

            def export(address):
                return subprocess.check_output(
                    [sys.executable, "scripts/export_wallet_key.py", address],
                    cwd=ROOT, env=env, text=True).strip()

            async def run():
                async with httpx.AsyncClient(base_url=url, timeout=90) as api:
                    await scenarios(api, chain, url, shop_url, shop, export)

            asyncio.run(run())
        finally:
            for p in reversed(procs):
                p.terminate()
                p.wait()
    print(f"\n{len(failures)} failed: {failures}" if failures else "\nAll wallet checks passed.")
    return bool(failures)


if __name__ == "__main__":
    sys.exit(main())
