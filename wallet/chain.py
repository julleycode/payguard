"""What a transaction would do, and what became of it."""

from dataclasses import dataclass, field

from eth_abi import encode

from db.models import OpenTransaction
from payment_gateway.reconcile import close_payment
from services import rpc
from services.market import market

USDC = {
    "eip155:8453": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
    "eip155:84532": "0x036CbD53842c5426634e7929541eC2318f3dCF7e",
}
WETH = "0x4200000000000000000000000000000000000006"
CBBTC = "0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf"
ETH = "ETH"
PERMIT2 = "0x000000000022D473030F116dDEE9F6B43aC78BA3".lower()
MULTICALL3 = "0xcA11bde05977b3631167028862bE2a173976CA11"  # getEthBalance

SETTLED_DEPTH = 30  # blocks

BALANCE_OF = "0x70a08231"
ALLOWANCE = "0xdd62ed3e"
GET_ETH_BALANCE = "0x4d2301cc"
TRANSFER_CALL = "0xa9059cbb"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
APPROVAL = "0x8c5be1e5ebec7d5bd14f71427d1e84f3dd0314c0f7b2291e5b200ac8c7c3b925"
APPROVAL_FOR_ALL = "0x17307eab39ab6107e8899845ad3d59bd9653f200f220920489ca2b5937696c31"


def tokens(network: str) -> dict[str, tuple[int, str]]:
    """Assets with a known price: lower-case address -> (decimals, price key)."""
    known = {USDC[network].lower(): (6, "usd"), WETH.lower(): (18, "eth")}
    if network == "eip155:8453":
        known[CBBTC.lower()] = (8, "btc")
    return known


async def usd_prices() -> dict[str, float]:
    prices = await market.prices()
    return {"usd": 1.0, "eth": prices["eth_usd"], "btc": prices["btc_usd"]}


def pad(address: str) -> str:
    return address.removeprefix("0x").lower().rjust(64, "0")


def as_address(topic: str) -> str:
    return "0x" + topic[-40:].lower()


def transfer_data(to: str, units: int) -> str:
    return TRANSFER_CALL + encode(["address", "uint256"], [to, units]).hex()


@dataclass
class Effects:
    """What a transaction does to the wallet, according to a simulation."""

    usd_out: float = 0.0
    usd_in: float = 0.0
    usd_max: float = 0.0  # most the called contract could take, whatever the simulation says
    sent_to: set[str] = field(default_factory=set)
    approvals: list[tuple[str, float | None]] = field(default_factory=list)  # spender, dollars
    unpriced: set[str] = field(default_factory=set)
    error: str | None = None


async def simulate(rpc_url: str, network: str, sender: str, to: str, value: int, data: str):
    known = tokens(network)
    prices = await usd_prices()

    def usd(asset: str, units: int) -> float:
        decimals, key = (18, "eth") if asset == ETH else known[asset]
        return units / 10**decimals * prices[key]

    balances = [
        {"from": sender, "to": token, "data": BALANCE_OF + pad(sender)} for token in known
    ] + [{"from": sender, "to": MULTICALL3, "data": GET_ETH_BALANCE + pad(sender)}]
    allowances = [
        {"from": sender, "to": token, "data": ALLOWANCE + pad(sender) + pad(to)} for token in known
    ]
    call = {"from": sender, "to": to, "value": hex(value), "data": data}
    [blocks] = await rpc.batch(
        rpc_url,
        [
            (
                "eth_simulateV1",
                [
                    {"blockStateCalls": [{"calls": [*allowances, *balances, call, *balances, *allowances]}]},
                    "latest",
                ],
            )
        ],
    )
    results = blocks[0]["calls"]
    allowed = results[: len(known)], results[-len(known) :]
    results = results[len(known) : -len(known)]
    n = len(balances)
    main = results[n]
    if main["status"] != "0x1":
        return Effects(error=(main.get("error") or {}).get("message", "transaction reverts"))

    me = sender.lower()
    effects = Effects()
    out: dict[str, int] = {ETH: value}
    if value:
        effects.sent_to.add(to.lower())
    for log in main["logs"]:
        token, topics = log["address"].lower(), log["topics"]
        if not topics:
            continue
        if topics[0] == APPROVAL_FOR_ALL and as_address(topics[1]) == me and int(log["data"], 16):
            effects.approvals.append((as_address(topics[2]), None))
        elif topics[0] in (TRANSFER, APPROVAL):
            if len(topics) < 3:
                effects.unpriced.add(token)  # not a standard token; cannot be judged
            elif as_address(topics[1]) == me:
                priced = token in known and len(topics) == 3
                units = int(log["data"], 16) if priced else 0
                if topics[0] == APPROVAL:
                    if not priced or units:
                        spent = usd(token, units) if priced else None
                        effects.approvals.append((as_address(topics[2]), spent))
                else:
                    effects.sent_to.add(as_address(topics[2]))
                    if priced:
                        out[token] = out.get(token, 0) + units
                    else:
                        effects.unpriced.add(token)

    # Balances are the second opinion: a transfer without a matching event still shows here
    for i, asset in enumerate([*known, ETH]):
        before, after = (int(results[j]["returnData"], 16) for j in (i, n + 1 + i))
        effects.usd_out += usd(asset, max(out.get(asset, 0), before - after, 0))
        effects.usd_in += usd(asset, max(after - before, 0))
        # Prices move and hostile contracts notice simulations. The worst case is what counts.
        exposed = value
        if asset != ETH:
            exposed = min(before, max(int(a[i]["returnData"], 16) for a in allowed))
        effects.usd_max += usd(asset, exposed)
    return effects


async def fees(rpc_url: str, sender: str, to: str, value: int, data: str) -> dict:
    """Gas settings for a transaction, and its cost in dollars at most."""
    call = {"from": sender, "to": to, "value": hex(value), "data": data}
    gas, block, tip = await rpc.batch(
        rpc_url,
        [
            ("eth_estimateGas", [call]),
            ("eth_getBlockByNumber", ["latest", False]),
            ("eth_maxPriorityFeePerGas", []),
        ],
    )
    gas = int(gas, 16) * 5 // 4
    tip = int(tip, 16)
    max_fee = int(block["baseFeePerGas"], 16) * 2 + tip
    return {
        "gas": gas,
        "maxFeePerGas": max_fee,
        "maxPriorityFeePerGas": tip,
        "usd": gas * max_fee / 1e18 * (await usd_prices())["eth"],
    }


async def close_if_final(rpc_url: str, tx: OpenTransaction) -> str | None:
    """Close a sent transaction once the chain has decided. Returns its final status."""
    # If the nonce was used some blocks ago, the receipt must exist by now, even on a node
    # that lags a little behind the one that answered first
    [head] = await rpc.batch(rpc_url, [("eth_blockNumber", [])])
    past = hex(max(int(head, 16) - SETTLED_DEPTH, 0))
    [count] = await rpc.batch(rpc_url, [("eth_getTransactionCount", [tx.address, past])])
    [receipt] = await rpc.batch(rpc_url, [("eth_getTransactionReceipt", [tx.tx_hash])])
    if receipt:
        status = "settled" if receipt["status"] == "0x1" else "failed"
    elif int(count, 16) > tx.nonce:
        status = "failed"  # another transaction took its place
    else:
        return None
    await close_payment(tx.tx_hash, status)
    return status


async def broadcast(rpc_url: str, tx: OpenTransaction) -> None:
    """Raises rpc.Rejected if the node refuses it for good."""
    try:
        await rpc.batch(rpc_url, [("eth_sendRawTransaction", [tx.raw])])
    except rpc.Rejected as e:
        final = e.code in (-32000, -32003, -32602)
        if final and "already known" not in str(e) and "nonce too low" not in str(e):
            raise


