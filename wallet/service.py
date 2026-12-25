"""
Signs for agents, after PayGuard has approved.

The agent holds a token, never a key, so it cannot pay without this service. Decisions rest on
what the signature commits to (recipient, amount, simulated effects), not on what the agent
says it is for. Everything is denied unless an operator allowed the recipient or contract.
"""

import asyncio
import hashlib
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone

from eth_utils import is_address
from sqlalchemy import delete, func, select, update

from db.database import LOCK_POOL_SIZE, async_session
from db.locks import sender_lock
from db.models import (
    AgentProfile,
    AgentWallet,
    Approval,
    OpenSettlement,
    OpenTransaction,
    Transaction,
    WalletRequest,
)
from engine.rules import violation
from payment_gateway.decision import (
    APPROVAL_HOURS,
    HELD,
    OUTGOING_POLICY,
    decide_and_record,
    find_counted,
)
from payment_gateway.monitor import normalize_address
from payment_gateway.reconcile import payment_key
from services import rpc
from wallet import chain
from wallet.keys import get_wallet, load_account
from wallet.watch import freeze_for_leaked_key

logger = logging.getLogger("payguard.wallet")

MAX_VALIDITY = 3600  # seconds a signed payment may stay usable
RECEIPT_WAIT = 20
DEFAULT_MAX_PER_TX = 5.0
MAX_WAITING = 5  # approvals one agent can have open
MIN_SWAP_RETURN = 0.95
ANYONE = "*"

AUTHORIZATION_TYPES = {
    "TransferWithAuthorization": [
        {"name": "from", "type": "address"},
        {"name": "to", "type": "address"},
        {"name": "value", "type": "uint256"},
        {"name": "validAfter", "type": "uint256"},
        {"name": "validBefore", "type": "uint256"},
        {"name": "nonce", "type": "bytes32"},
    ]
}
USDC_DOMAIN = {"eip155:8453": "USD Coin", "eip155:84532": "USDC"}


class WalletError(Exception):
    def __init__(self, status: int, code: str, reason: str, **extra):
        super().__init__(reason)
        self.extra = extra
        self.status, self.code, self.reason = status, code, reason


def _allows(wallet: AgentWallet, recipient: str) -> bool:
    recipient = recipient.lower()
    return (
        ANYONE in wallet.recipients
        or recipient in wallet.recipients
        or recipient == wallet.address.lower()
    )


class WalletService:
    def __init__(self, orchestrator, network: str, rpc_url: str):
        self.orchestrator = orchestrator
        self.network = network
        self.rpc_url = rpc_url
        self.usdc = chain.USDC[network]
        self.chain_id = int(network.split(":")[1])
        # Slow nodes must not use up all lock connections, or every other agent would wait
        self._slots = asyncio.Semaphore(max(1, LOCK_POOL_SIZE // 2))

    # --- x402 ---

    async def sign_payment(self, wallet: AgentWallet, primary_type, domain, message) -> str:
        """Sign an x402 payment (EIP-3009). Nothing else can be signed: permits and other
        messages can hand over a wallet without any transaction."""
        if primary_type != "TransferWithAuthorization":
            raise WalletError(422, "not_signable", f"{primary_type} messages are never signed")
        try:
            right_token = (
                int(domain["chainId"]) == self.chain_id
                and domain["verifyingContract"].lower() == self.usdc.lower()
            )
            auth = {
                "from": normalize_address(message["from"]),
                "to": normalize_address(message["to"]),
                **{k: int(message[k]) for k in ("value", "validAfter", "validBefore")},
                "nonce": bytes.fromhex(message["nonce"].removeprefix("0x")),
            }
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            raise WalletError(422, "invalid_message", f"Malformed payment: {e!r}") from e
        now = int(time.time())
        if not right_token:
            raise WalletError(422, "not_signable", f"Only USDC on {self.network} can be paid")
        if auth["from"] != wallet.address or not is_address(auth["to"]) or len(auth["nonce"]) != 32:
            raise WalletError(422, "invalid_message", "Wrong sender, recipient or nonce")
        if not 0 < auth["value"] < 2**128:
            raise WalletError(422, "invalid_message", "Invalid amount")
        if auth["validAfter"] > now or not now < auth["validBefore"] <= now + MAX_VALIDITY:
            raise WalletError(422, "invalid_message", "Must be valid now, for an hour at most")

        nonce = auth["nonce"].hex()
        pid = payment_key(wallet.address, nonce)
        async with sender_lock(wallet.address):
            wallet = await self._reload(wallet)
            if await find_counted(pid):
                raise WalletError(409, "nonce_already_used", "This payment was already signed")
            await self._decide(
                wallet,
                pid,
                method="SIGN",
                label=f"X402 {auth['to']}",
                receiver=auth["to"],
                usd=auth["value"] / 1e6,
                violations=self._recipient_violations(wallet, {auth["to"]}),
                fingerprint=f"{auth['to']}|{auth['value']}",
                rows=[
                    OpenSettlement(
                        pid=pid,
                        payer=wallet.address,
                        nonce=nonce,
                        valid_before=auth["validBefore"],
                        asset=self.usdc,
                    )
                ],
            )
        signed = load_account(wallet).sign_typed_data(
            domain_data={
                "name": USDC_DOMAIN[self.network],
                "version": "2",
                "chainId": self.chain_id,
                "verifyingContract": self.usdc,
            },
            message_types=AUTHORIZATION_TYPES,
            message_data=auth,
        )
        return "0x" + bytes(signed.signature).hex()

    # --- transactions ---

    async def transfer(self, wallet, to: str, units: int, request_id: str | None) -> dict:
        data = chain.transfer_data(to, units)
        return await self.send(wallet, self.usdc, 0, data, request_id, receiver=to)

    async def send(self, wallet, to, value, data, request_id=None, receiver=None) -> dict:
        """Simulate, decide, sign and send. `receiver` marks a plain USDC transfer."""
        async with self._slots, sender_lock(wallet.address):
            wallet = await self._reload(wallet)
            if request_id and (earlier := await self._earlier(wallet, request_id)):
                return await self._outcome(earlier)
            await self._finish_previous(wallet)

            effects, count = await asyncio.gather(
                chain.simulate(self.rpc_url, self.network, wallet.address, to, value, data),
                rpc.batch(
                    self.rpc_url, [("eth_getTransactionCount", [wallet.address, "latest"])]
                ),
            )
            if int(count[0], 16) > wallet.next_nonce:
                await freeze_for_leaked_key(wallet.address)
                raise WalletError(403, "blocked", "The key was used outside PayGuard")
            if effects.error:
                raise WalletError(422, "would_fail", f"Transaction would fail: {effects.error}")
            gas = await chain.fees(self.rpc_url, wallet.address, to, value, data)

            signed = load_account(wallet).sign_transaction(
                {
                    "type": 2,
                    "chainId": self.chain_id,
                    "nonce": wallet.next_nonce,
                    "to": normalize_address(to),
                    "value": value,
                    "data": data,
                    **{k: v for k, v in gas.items() if k != "usd"},
                }
            )
            tx_hash = "0x" + bytes(signed.hash).hex()
            open_tx = OpenTransaction(
                tx_hash=tx_hash,
                address=wallet.address,
                nonce=wallet.next_nonce,
                raw="0x" + bytes(signed.raw_transaction).hex(),
            )
            moved = AgentWallet(address=wallet.address, next_nonce=wallet.next_nonce + 1)
            rows = [open_tx, moved]
            if request_id:
                rows.append(
                    WalletRequest(address=wallet.address, request_id=request_id, tx_hash=tx_hash)
                )
            if receiver or data == "0x":
                receiver = receiver or to
                method, label = "TRANSFER", f"TRANSFER {normalize_address(receiver)}"
            else:
                method, label = "CALL", f"CALL {normalize_address(to)} {data[:10]}"
            await self._decide(
                wallet,
                tx_hash,
                method=method,
                label=label,
                receiver=normalize_address(receiver or to),
                usd=max(effects.usd_out, effects.usd_max) + gas["usd"],
                fingerprint=f"{to}|{value}|{data}",
                violations=await self._effect_violations(wallet, to, data, effects),
                rows=rows,
            )
            # Booked first, sent second: after a crash here, the reconciler sends it again
            try:
                await chain.broadcast(self.rpc_url, open_tx)
            except rpc.Rejected as e:
                await self._undo(open_tx)
                raise WalletError(502, "rejected_by_node", str(e)) from e
            except rpc.RpcError as e:
                logger.warning("Sending %s is unconfirmed, will retry: %r", tx_hash, e)
        return await self._outcome(tx_hash, wait=RECEIPT_WAIT)

    # --- internals ---

    @staticmethod
    async def _reload(wallet: AgentWallet) -> AgentWallet:
        """Read again under the lock: an operator may have changed the limits meanwhile."""
        current = await get_wallet(wallet.address)
        if current is None or current.token_hash != wallet.token_hash:
            raise WalletError(401, "unauthorized", "Token was replaced")
        return current

    async def _decide(
        self, wallet, pid, method, label, receiver, usd, violations, rows, fingerprint
    ):
        """Raises WalletError unless approved."""
        hold = None
        if wallet.approve_above is not None and usd > wallet.approve_above:
            fingerprint = hashlib.sha256(f"{method}|{fingerprint}".lower().encode()).hexdigest()
            approval = await self._find_approval(wallet.address, fingerprint)
            if approval is None:
                await self._limit_waiting(wallet.address)
                hold = Approval(
                    id="ap_" + secrets.token_hex(8),
                    created_at=datetime.now(timezone.utc),
                    address=wallet.address,
                    fingerprint=fingerprint,
                    action=label,
                    receiver=receiver,
                    amount_usd=usd,
                    status="waiting",
                )
            elif approval.status == "waiting":
                raise self._waiting(approval)
            elif approval.status == "denied":
                raise WalletError(403, "blocked", "A person refused this payment")
            elif usd > approval.amount_usd * 1.05:
                raise WalletError(403, "blocked", "Costs more now than what was approved")
            else:
                rows = [*rows, Approval(id=approval.id, status="used")]
        denial = await decide_and_record(
            self.orchestrator,
            {
                "timestamp": datetime.now(timezone.utc),
                "sender": wallet.address,
                "receiver": receiver,
                "amount_usd": usd,
                "endpoint": label,
                "method": method,
                "network": self.network,
            },
            pid,
            policy=OUTGOING_POLICY,
            violations=violations,
            rows=rows,
            hold=hold,
        )
        if denial == HELD:
            raise self._waiting(hold)
        if denial:
            raise WalletError(403, "blocked", denial)

    @staticmethod
    def _waiting(approval: Approval) -> WalletError:
        return WalletError(
            403,
            "approval_required",
            "A person has to approve this. Send the same request again once they have.",
            approval_id=approval.id,
        )

    @staticmethod
    async def _limit_waiting(address: str) -> None:
        """An agent must not be able to bury a real request under hundreds of others."""
        since = datetime.now(timezone.utc) - timedelta(hours=APPROVAL_HOURS)
        async with async_session() as session:
            waiting = await session.scalar(
                select(func.count(Approval.id)).where(
                    Approval.address == address,
                    Approval.status == "waiting",
                    Approval.created_at > since,
                )
            )
        if waiting >= MAX_WAITING:
            raise WalletError(429, "too_many_waiting", "Too many payments wait for approval")

    @staticmethod
    async def _find_approval(address: str, fingerprint: str) -> Approval | None:
        since = datetime.now(timezone.utc) - timedelta(hours=APPROVAL_HOURS)
        async with async_session() as session:
            return await session.scalar(
                select(Approval)
                .where(
                    Approval.address == address,
                    Approval.fingerprint == fingerprint,
                    Approval.status != "used",
                    Approval.created_at > since,
                )
                .order_by(Approval.created_at.desc())
                .limit(1)
            )

    @staticmethod
    def _recipient_violations(wallet, recipients) -> list[dict]:
        return [
            violation("recipient_not_allowed", f"{normalize_address(r)} is not an allowed recipient")
            for r in sorted(recipients)
            if not _allows(wallet, r)
        ]

    async def _effect_violations(self, wallet, to, data, effects) -> list[dict]:
        to = to.lower()
        found = []
        if to == chain.PERMIT2:
            return [violation("contract_not_allowed", "Permit2 can hand tokens to anyone")]
        swap = wallet.contracts.get(to) == "swap" and to not in chain.tokens(self.network)
        if swap and effects.usd_in < effects.usd_out * MIN_SWAP_RETURN:
            found.append(
                violation(
                    "bad_swap",
                    f"Pays ${effects.usd_out:.4f} and returns only ${effects.usd_in:.4f}",
                )
            )
        if data == "0x" or to in chain.tokens(self.network):
            # Plain transfers, and calls to a token itself: whoever receives must be allowed
            # (ETH sent to an allowed wrapper contract stays the wallet's own)
            receivers = effects.sent_to - ({to} if to in wallet.contracts else set())
            found += self._recipient_violations(wallet, receivers)
        elif to not in wallet.contracts:
            found.append(violation("contract_not_allowed", f"{to} is not an allowed contract"))
        for token in sorted(effects.unpriced):
            found.append(violation("unpriced_asset", f"Cannot value a transfer of {token}"))
        limit = await self._max_per_tx(wallet.address)
        for spender, usd in effects.approvals:
            if spender not in wallet.contracts:
                found.append(
                    violation("spender_not_allowed", f"Approves {spender}, not an allowed contract")
                )
            elif usd is None or usd > limit:
                known = usd is not None and usd < 1e9
                size = f"${usd:.2f}" if known else "an unlimited amount"
                found.append(
                    violation("approval_too_large", f"Approves {size}, the limit is ${limit:.2f}")
                )
        return found

    @staticmethod
    async def _max_per_tx(address: str) -> float:
        async with async_session() as session:
            limit = await session.scalar(
                select(AgentProfile.max_per_tx).where(AgentProfile.address == address)
            )
        return DEFAULT_MAX_PER_TX if limit is None else limit

    @staticmethod
    async def _earlier(wallet, request_id: str) -> str | None:
        async with async_session() as session:
            earlier = await session.get(WalletRequest, (wallet.address, request_id))
        return earlier.tx_hash if earlier else None

    async def _open(self, **where) -> OpenTransaction | None:
        async with async_session() as session:
            result = await session.execute(select(OpenTransaction).filter_by(**where).limit(1))
            return result.scalars().first()

    async def _finish_previous(self, wallet) -> None:
        """One transaction at a time, so each decision sees the result of the last."""
        previous = await self._open(address=wallet.address)
        if previous and not await chain.close_if_final(self.rpc_url, previous):
            raise WalletError(
                409, "previous_pending", f"Transaction {previous.tx_hash} is not final yet"
            )

    @staticmethod
    async def _undo(tx: OpenTransaction) -> None:
        """Forget a transaction no node accepted. All at once: a budget released without the
        nonce, or the reverse, would block the wallet for good."""
        async with async_session() as session:
            await session.execute(
                update(Transaction)
                .where(Transaction.tx_hash == tx.tx_hash, Transaction.status == "pending")
                .values(status="failed")
            )
            await session.execute(
                update(AgentWallet)
                .where(AgentWallet.address == tx.address)
                .values(next_nonce=tx.nonce)
            )
            for model in (OpenTransaction, WalletRequest):
                await session.execute(delete(model).where(model.tx_hash == tx.tx_hash))
            await session.commit()

    async def _outcome(self, tx_hash: str, wait: float = 0) -> dict:
        end = time.monotonic() + wait
        while open_tx := await self._open(tx_hash=tx_hash):
            try:
                if await chain.close_if_final(self.rpc_url, open_tx):
                    break
            except rpc.RpcError as e:
                logger.warning("Cannot look up %s yet: %r", tx_hash, e)
            if time.monotonic() >= end:
                return {"tx_hash": tx_hash, "status": "pending"}
            await asyncio.sleep(0.5)
        settled = await find_counted(tx_hash)
        return {"tx_hash": tx_hash, "status": settled.status if settled else "failed"}


def new_external_id() -> str:
    return "ext-" + secrets.token_hex(16)

