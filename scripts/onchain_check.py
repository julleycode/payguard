"""
Check that approved payments move real USDC and denied ones do not.

Runs the PayGuard server and the x402 SDK's own facilitator against a local copy (fork) of
Base Sepolia, with the USDC contract deployed there. Nothing is sent to the public network and
no funded wallet is needed. Requires Foundry's anvil: https://getfoundry.sh

    python scripts/onchain_check.py        # ANVIL=/path/to/anvil if it is not on PATH
"""

import asyncio
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import httpx
import uvicorn
from eth_account import Account
from fastapi import FastAPI
from web3 import Web3
from x402 import x402Client, x402Facilitator
from x402.http import x402HTTPClient
from x402.http.utils import decode_payment_response_header
from x402.mechanisms.evm import EthAccountSigner, FacilitatorWeb3Signer
from x402.mechanisms.evm.exact import register_exact_evm_facilitator
from x402.mechanisms.evm.exact.register import register_exact_evm_client
from x402.schemas import PaymentPayload, PaymentRequirements

NETWORK = "eip155:84532"
USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
FORK_URL = os.getenv("FORK_URL", "https://sepolia.base.org")
ABI = [
    {"name": n, "type": "function", "stateMutability": m, "inputs": [
        {"name": f"a{i}", "type": t} for i, t in enumerate(ins)],
     "outputs": [{"name": "", "type": t} for t in outs]}
    for n, m, ins, outs in [
        ("balanceOf", "view", ["address"], ["uint256"]),
        ("masterMinter", "view", [], ["address"]),
        ("configureMinter", "nonpayable", ["address", "uint256"], ["bool"]),
        ("mint", "nonpayable", ["address", "uint256"], ["bool"]),
        ("transfer", "nonpayable", ["address", "uint256"], ["bool"]),
    ]
]
failures = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{f'  ({detail})' if detail else ''}", flush=True)
    if not ok:
        failures.append(name)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(test, what, seconds=40):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if test():
                return
        except Exception:
            pass
        time.sleep(0.2)
    raise SystemExit(f"{what} did not start")


async def until(test, seconds=15):
    end = time.time() + seconds
    while time.time() < end and not test():
        await asyncio.sleep(0.3)


class Chain:
    def __init__(self, url, usdc=USDC):
        self.w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 60}))
        self.usdc = self.w3.eth.contract(address=usdc, abi=ABI)

    def rpc(self, method, *params):
        reply = self.w3.provider.make_request(method, list(params))
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply["result"]

    def send_as(self, sender, call):
        """Send from any address; only possible on the local copy."""
        self.rpc("anvil_setBalance", sender, hex(10**18))
        self.rpc("anvil_impersonateAccount", sender)
        receipt = self.w3.eth.wait_for_transaction_receipt(call.transact({"from": sender}))
        assert receipt.status == 1

    def fund(self, address, units):
        master = self.usdc.functions.masterMinter().call()
        self.send_as(master, self.usdc.functions.configureMinter(master, units))
        self.send_as(master, self.usdc.functions.mint(address, units))

    def balance(self, address):
        return self.usdc.functions.balanceOf(address).call()


def facilitator_app(signer, before_settle, network=NETWORK):
    facilitator = x402Facilitator()
    register_exact_evm_facilitator(facilitator, signer, network)
    app = FastAPI()

    @app.get("/supported")
    async def supported():
        kinds = [{"x402Version": 2, "scheme": "exact", "network": network}]
        return {"kinds": kinds, "extensions": [], "signers": {}}

    # The SDK signer blocks while it waits for the chain, so each call gets a thread
    def run(method, body):
        payload = PaymentPayload.model_validate(body["paymentPayload"])
        needs = PaymentRequirements.model_validate(body["paymentRequirements"])
        result = asyncio.run(getattr(facilitator, method)(payload, needs))
        return result.model_dump(by_alias=True, exclude_none=True)

    @app.post("/verify")
    def verify(body: dict):
        return run("verify", body)

    @app.post("/settle")
    def settle(body: dict):
        if before_settle:
            before_settle.pop()(body["paymentPayload"]["payload"]["authorization"]["from"])
        return run("settle", body)

    return app


class Agent:
    def __init__(self):
        account = Account.create()
        self.address = account.address
        client = x402Client()
        register_exact_evm_client(client, EthAccountSigner(account))
        self.http = x402HTTPClient(client)

    async def sign(self, api, path="/api/market-data", method="GET"):
        offer = await api.request(method, path)
        headers, _ = await self.http.handle_402_response(
            dict(offer.headers), offer.content, str(offer.request.url)
        )
        return headers


async def scenarios(api, chain, seller, db, before_settle):
    def rows(agent):
        with sqlite3.connect(db) as con:
            return [r[0] for r in con.execute(
                "SELECT status FROM transactions WHERE lower(sender)=lower(?) ORDER BY id",
                (agent.address,))]

    def profile(agent, cap=5.0, status="active"):
        with sqlite3.connect(db) as con:
            con.execute(
                "INSERT INTO agent_profiles(address,name,daily_cap,max_per_tx,status,total_spent,"
                "total_transactions) VALUES (?,'a',?,5,?,0,0)", (agent.address, cap, status))

    get = "/api/market-data"
    start = 1_000_000  # 1 USDC

    a = Agent()
    chain.fund(a.address, start)
    signed = await a.sign(api)
    r = await api.get(get, headers=signed)
    check("payment accepted, data returned", r.status_code == 200 and "btc_usd" in r.json())
    tx = decode_payment_response_header(r.headers["PAYMENT-RESPONSE"]).transaction
    receipt = chain.w3.eth.get_transaction_receipt(tx)
    check("transaction is on chain and succeeded", receipt.status == 1, tx[:18])
    check("exactly $0.001 left the agent and reached the seller",
          (chain.balance(a.address), chain.balance(seller)) == (start - 1000, 1000))
    r = await api.get(get, headers=signed)
    check("same signature again: refused, no money moved",
          r.status_code == 402 and chain.balance(seller) == 1000)

    r = await api.post("/api/generate-report",
                       headers=await a.sign(api, "/api/generate-report", "POST"))
    check("$0.005 report charged exactly", r.status_code == 200 and chain.balance(seller) == 6000)

    b = Agent()
    chain.fund(b.address, start)
    profile(b, status="frozen")
    r = await api.get(get, headers=await b.sign(api))
    check("frozen agent: refused, balance untouched",
          r.status_code == 402 and chain.balance(b.address) == start)

    c = Agent()
    chain.fund(c.address, start)
    profile(c, cap=0.004)
    signed = [await c.sign(api) for _ in range(20)]
    codes = [r.status_code for r in
             await asyncio.gather(*[api.get(get, headers=h) for h in signed])]
    check("cap of 4 payments, 20 in parallel: 4 paid on chain",
          codes.count(200) == 4 and chain.balance(c.address) == start - 4000,
          f"{codes.count(200)} accepted")

    d = Agent()
    r = await api.get(get, headers=await d.sign(api))
    check("wallet without USDC: refused", r.status_code == 402)

    e = Agent()
    chain.fund(e.address, start)
    before_settle.append(lambda payer: chain.send_as(
        payer, chain.usdc.functions.transfer("0x000000000000000000000000000000000000dEaD", start)))
    r = await api.get(get, headers=await e.sign(api))
    check("wallet emptied after approval: no data given, not booked as paid",
          r.status_code == 402 and "btc_usd" not in r.text and rows(e) != ["settled"], rows(e))

    f = Agent()
    chain.fund(f.address, start)
    signed = await f.sign(api)
    chain.rpc("evm_setAutomine", False)
    r = await api.get(get, headers=signed)
    status = rows(f)
    chain.rpc("evm_mine")
    chain.rpc("evm_setAutomine", True)
    check("chain too slow to confirm: money may move, so it still counts towards the cap",
          status == ["pending"] and chain.balance(f.address) == start - 1000,
          f"HTTP {r.status_code}, row {status}")
    await until(lambda: rows(f) == ["settled"])
    check("PayGuard then finds the transfer on chain by itself", rows(f) == ["settled"], rows(f))

    g = Agent()
    chain.fund(g.address, start)
    signed = await g.sign(api)
    chain.rpc("evm_setAutomine", False)
    await api.get(get, headers=signed)
    chain.rpc("anvil_dropAllTransactions")
    chain.rpc("evm_setAutomine", True)
    await asyncio.sleep(3)
    before = rows(g)
    chain.rpc("evm_increaseTime", 3600)
    chain.rpc("evm_mine")
    await until(lambda: rows(g) == ["failed"])
    check("transfer lost for good: budget held until it expires, then released",
          before == ["pending"] and rows(g) == ["failed"]
          and chain.balance(g.address) == start, f"{before} -> {rows(g)}")

    with sqlite3.connect(db) as con:
        booked = round(con.execute(
            "SELECT sum(amount_usd) FROM transactions WHERE status IN ('settled','pending')"
        ).fetchone()[0] * 1e6)
    check("PayGuard's books equal the seller's on-chain balance",
          booked == chain.balance(seller), f"{booked} = {chain.balance(seller)} units")


def main():
    chain_port, fac_port, api_port = free_port(), free_port(), free_port()
    seller = Account.create().address
    before_settle = []
    with tempfile.TemporaryDirectory() as tmp:
        procs = [subprocess.Popen(
            [os.getenv("ANVIL", "anvil"), "--fork-url", FORK_URL, "--port", str(chain_port),
             "--silent"])]
        try:
            chain = Chain(f"http://127.0.0.1:{chain_port}")
            wait_for(chain.w3.is_connected, "anvil")
            print(f"Copied Base Sepolia at block {chain.w3.eth.block_number}")

            key = Account.create()
            chain.rpc("anvil_setBalance", key.address, hex(10**18))
            signer = FacilitatorWeb3Signer(
                key.key.hex(), f"http://127.0.0.1:{chain_port}", confirmation_timeout_seconds=5)
            server = uvicorn.Server(uvicorn.Config(
                facilitator_app(signer, before_settle), port=fac_port, log_level="error"))
            threading.Thread(target=server.run, daemon=True).start()
            wait_for(lambda: server.started, "facilitator")

            db = f"{tmp}/check.db"
            procs.append(subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "main:app", "--port", str(api_port),
                 "--log-level", "warning"],
                cwd=ROOT,
                env={**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{db}",
                     "FACILITATOR_URL": f"http://127.0.0.1:{fac_port}", "NETWORK": NETWORK,
                     "SERVER_EVM_ADDRESS": seller, "TESTNET_MODE": "false",
                     "PAYGUARD_API_KEY": "check", "RATE_LIMIT_PER_MINUTE": "0",
                     "PAYMENT_RPC_URL": f"http://127.0.0.1:{chain_port}",
                     "RECONCILE_INTERVAL_SECONDS": "1", "LLM_API_URL": ""}))
            url = f"http://127.0.0.1:{api_port}"
            wait_for(lambda: httpx.get(f"{url}/health").status_code == 200, "PayGuard")

            async def run():
                async with httpx.AsyncClient(base_url=url, timeout=90) as api:
                    await scenarios(api, chain, seller, db, before_settle)

            asyncio.run(run())
        finally:
            for p in reversed(procs):
                p.terminate()
                p.wait()
    print(f"\n{len(failures)} failed: {failures}" if failures else "\nAll on-chain checks passed.")
    return bool(failures)


if __name__ == "__main__":
    sys.exit(main())
