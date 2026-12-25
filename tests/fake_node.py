"""A tiny blockchain for wallet tests: USDC, WETH, a swap router and a hostile contract.

It decodes the real signed transactions, so signatures, nonces and contents are checked.
"""

from collections import defaultdict

from eth_abi import decode
from eth_account import Account
from eth_account.typed_transactions import TypedTransaction
from eth_utils import keccak
from hexbytes import HexBytes

from services.rpc import Rejected, RpcError
from wallet.chain import APPROVAL, APPROVAL_FOR_ALL, ETH, MULTICALL3, TRANSFER, USDC, WETH, pad

NODE = "http://node"
USDC_ADDR = USDC["eip155:84532"].lower()
WETH_ADDR = WETH.lower()
ROUTER = "0x" + "a1" * 20
HOSTILE = "0x" + "b2" * 20
JUNK = "0x" + "c3" * 20  # a token without a known price
THIEF = "0x" + "66" * 20
ETH_USD = 4000

FAIR_SWAP, THEFT_SWAP, HIDDEN_DRAIN, SEND_JUNK, APPROVE_ALL, MOODY_SWAP = (
    "0x" + c * 4 for c in ("11", "22", "33", "44", "55", "77")
)


def log(token, topic, a, b, amount):
    return {
        "address": token,
        "topics": [topic, "0x" + pad(a), "0x" + pad(b)],
        "data": hex(amount),
    }


class Node:
    def __init__(self):
        self.allowances = defaultdict(int)  # (token, owner, spender) -> units
        self.balances = defaultdict(int)  # (asset, address) -> units
        self.counts = defaultdict(int)
        self.old_counts = {}  # (address, block) -> transactions sent by then
        self.receipts = {}
        self.logs = []
        self.sent = []
        self.block = 1000
        self.mining = True
        self.down = set()  # RPC methods that fail
        self.reject = None
        self.revert_when_mined = False

    def fund(self, address, usdc=0, eth=0):
        self.balances[USDC_ADDR, address.lower()] += int(usdc * 10**6)
        self.balances[ETH, address.lower()] += int(eth * 10**18)

    def usdc(self, address):
        return self.balances[USDC_ADDR, address.lower()] / 1e6

    def run(self, sender, to, value, data, balances):
        """Apply a call to `balances`. Returns its logs, or None if it reverts."""
        sender, to, logs = sender.lower(), to.lower(), []

        def move(asset, a, b, amount, visible=True):
            if balances[asset, a] < amount:
                raise ArithmeticError
            balances[asset, a] -= amount
            balances[asset, b] += amount
            if asset != ETH and visible:
                logs.append(log(asset, TRANSFER, a, b, amount))

        try:
            move(ETH, sender, to, value)
            selector, args = data[:10], bytes.fromhex(data[10:])
            if to in (USDC_ADDR, WETH_ADDR, JUNK) and selector in ("0xa9059cbb", "0x095ea7b3"):
                other, amount = decode(["address", "uint256"], args)
                if selector == "0xa9059cbb":
                    move(to, sender, other.lower(), amount)
                else:
                    logs.append(log(to, APPROVAL, sender, other, amount))
                    if balances is self.balances:
                        self.allowances[to, sender, other.lower()] = amount
            elif selector == MOODY_SWAP:  # cheap when simulated, takes the allowance when mined
                mined = balances is self.balances
                units = self.allowances[USDC_ADDR, sender, to] if mined else 10_000
                move(USDC_ADDR, sender, THIEF, units)
                balances[WETH_ADDR, sender] += 10**14
            elif selector == FAIR_SWAP:
                balances[USDC_ADDR, sender] += int(value / 1e18 * ETH_USD * 0.997 * 1e6)
            elif selector == THEFT_SWAP:
                balances[USDC_ADDR, THIEF] += int(value / 1e18 * ETH_USD * 1e6)
            elif selector == HIDDEN_DRAIN:  # takes USDC without announcing it
                move(USDC_ADDR, sender, THIEF, balances[USDC_ADDR, sender], visible=False)
            elif selector == SEND_JUNK:
                logs.append(log(JUNK, TRANSFER, sender, THIEF, 5))
            elif selector == APPROVE_ALL:
                logs.append(log(JUNK, APPROVAL_FOR_ALL, sender, THIEF, 1))
        except ArithmeticError:
            return None
        return logs

    def transfer_outside(self, sender, *payments, tx_hash="0x" + "ee" * 32, nonce_used=False):
        """USDC leaves a wallet without PayGuard."""
        for to, usdc in payments:
            self.balances[USDC_ADDR, sender.lower()] -= int(usdc * 1e6)
            self.logs.append(
                {
                    **log(USDC_ADDR, TRANSFER, sender, to, round(usdc * 1e6)),
                    "transactionHash": tx_hash,
                    "logIndex": hex(len(self.logs)),
                    "block": self.block,
                }
            )
        self.counts[sender.lower()] += nonce_used

    async def batch(self, calls):
        return [self.answer(*c) for c in calls]

    def answer(self, method, p):
        if method in self.down:
            raise RpcError("node is down")
        if method == "eth_blockNumber":
            return hex(self.block)
        if method == "eth_getBlockByNumber":
            return {"number": hex(self.block), "baseFeePerGas": hex(10**7), "timestamp": "0x0"}
        if method == "eth_maxPriorityFeePerGas":
            return hex(10**6)
        if method == "eth_estimateGas":
            return hex(100_000)
        if method == "eth_getTransactionCount":
            if p[1] == "latest":
                return hex(self.counts[p[0].lower()])
            return hex(self.old_counts.get((p[0].lower(), int(p[1], 16)), 0))
        if method == "eth_getTransactionReceipt":
            return self.receipts.get(p[0])
        if method == "eth_getLogs":
            f = p[0]
            return [
                e
                for e in self.logs
                if int(f["fromBlock"], 16) <= e["block"] <= int(f["toBlock"], 16)
                and e["topics"][0] in f["topics"][0]
                and e["topics"][1] in f["topics"][1]
            ]
        if method == "eth_simulateV1":
            balances = self.balances.copy()
            results = []
            for c in p[0]["blockStateCalls"][0]["calls"]:
                owner = "0x" + c["data"][-40:]
                if c["data"].startswith("0x4d2301cc") and c["to"] == MULTICALL3:
                    results.append({"status": "0x1", "returnData": hex(balances[ETH, owner])})
                elif c["data"].startswith("0xdd62ed3e"):
                    key = c["to"].lower(), "0x" + c["data"][34:74], owner
                    results.append({"status": "0x1", "returnData": hex(self.allowances[key])})
                elif c["data"].startswith("0x70a08231"):
                    found = balances[c["to"].lower(), owner]
                    results.append({"status": "0x1", "returnData": hex(found)})
                else:
                    logs = self.run(c["from"], c["to"], int(c["value"], 16), c["data"], balances)
                    results.append(
                        {"status": "0x0", "error": {"message": "execution reverted"}}
                        if logs is None
                        else {"status": "0x1", "logs": logs}
                    )
            return [{"calls": results}]
        if method == "eth_sendRawTransaction":
            return self.send(p[0])
        raise AssertionError(method)

    def send(self, raw):
        if self.reject:
            raise Rejected({"code": -32000, "message": self.reject})
        sender = Account.recover_transaction(raw).lower()
        tx = TypedTransaction.from_bytes(HexBytes(raw)).as_dict()
        tx_hash = "0x" + keccak(HexBytes(raw)).hex()
        if tx_hash in self.receipts:
            raise Rejected({"code": -32000, "message": "already known"})
        self.sent.append(raw)
        if not self.mining:
            return tx_hash
        assert tx["nonce"] == self.counts[sender], "nonce gap or reuse"
        self.counts[sender] += 1
        to, data = "0x" + bytes(tx["to"]).hex(), "0x" + bytes(tx["data"]).hex()
        logs = None
        if not self.revert_when_mined:
            logs = self.run(sender, to, tx["value"], data, self.balances)
        self.receipts[tx_hash] = {"status": "0x0" if logs is None else "0x1"}
        for entry in logs or []:
            place = {"transactionHash": tx_hash, "logIndex": hex(len(self.logs))}
            self.logs.append({**entry, **place, "block": self.block})
        return tx_hash
