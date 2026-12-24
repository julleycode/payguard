"""
Payment guard: decides on every X402 payment BEFORE it settles.

Flow per payment:
  1. after_verify  - the signature is valid, so the payer is known. Evaluate, then store
                     the row as "pending" (which reserves the spend) or "blocked".
                     Blocked payments are aborted: no handler runs, no money moves.
  2. after_settle  - mark the row "settled" and store the transaction hash.
  3. cancel/failure - mark the row "failed" and release the reserved spend.
If the outcome of a settlement is unknown, the row stays "pending" until reconcile.py has
looked it up on chain.

Any internal error denies the payment. Payments of one agent are evaluated one at a time
(db/locks.py), so parallel requests cannot exceed a cap.
"""

import hashlib
import json
import logging
from datetime import datetime, timezone

from sqlalchemy import select, update
from x402 import AbortResult

from agents.orchestrator import PayGuardOrchestrator
from db.database import async_session
from db.locks import sender_lock
from db.models import AgentProfile, AgentWallet, OpenSettlement, Transaction
from engine.rules import payments_stopped
from payment_gateway.decision import decide_and_record, find_counted
from payment_gateway.monitor import extract_payer_from_payload, normalize_address
from payment_gateway.reconcile import close_payment, payment_key

logger = logging.getLogger("payguard.guard")

USDC_DECIMALS = 6


def payment_id(payment_payload) -> str:
    """Stable ID of a signed payment: same authorization, same ID, whatever its encoding."""
    inner = payment_payload.payload
    auth = inner.get("authorization") or {}
    nonce = auth.get("nonce")
    if nonce:
        return payment_key(extract_payer_from_payload(payment_payload), str(nonce))
    key = json.dumps(inner, sort_keys=True, default=str)
    return "0x" + hashlib.sha256(key.encode()).hexdigest()


class PaymentGuard:
    def __init__(self, orchestrator: PayGuardOrchestrator, network: str):
        self.orchestrator = orchestrator
        self.network = network

    def register(self, resource_server) -> None:
        resource_server.on_after_verify(self.after_verify)
        resource_server.on_after_settle(self.after_settle)
        resource_server.on_settle_failure(self.on_settle_failure)
        resource_server.on_verified_payment_canceled(self.on_canceled)

    # --- x402 hooks ---

    async def after_verify(self, context) -> AbortResult | None:
        if not context.result.is_valid:
            return None
        try:
            denial = await self._authorize(context)
        except Exception:
            # x402 ignores errors raised by this hook, which would let the payment through
            logger.exception("Evaluation failed, denying payment")
            denial = "payguard_unavailable"
        return AbortResult(reason=denial, message=denial) if denial else None

    async def after_settle(self, context) -> None:
        # The money has moved: a bookkeeping error must not turn into a failed response
        pid = payment_id(context.payment_payload)
        try:
            if not await close_payment(pid, "settled", context.result.transaction):
                logger.error("Settled payment %s has no pending row", pid)
        except Exception:
            logger.exception("Could not record settlement; row stays pending")

    async def on_settle_failure(self, context) -> None:
        # No result (timeout, bad gateway) or a transaction hash means a transfer may still go
        # through. The row then stays pending, counts towards the caps, and is closed by
        # payment_gateway/reconcile.py once the chain has the answer.
        if context.result is not None and not context.result.transaction:
            await self._release(context)
        else:
            logger.error(
                "Settlement outcome unknown for %s: %r",
                payment_id(context.payment_payload),
                context.result or context.error,
            )

    async def on_canceled(self, context) -> None:
        # Also fires when after_verify aborts; there is no pending row to release then,
        # except for a replay, where the row belongs to the original payment.
        if context.reason != "after_verify_aborted":
            await self._release(context)

    # --- internals ---

    async def _authorize(self, context) -> str | None:
        """Evaluate and record the payment. Returns a denial reason, or None to allow."""
        payload = context.payment_payload
        payer = context.result.payer or extract_payer_from_payload(payload)
        if not payer or payer == "unknown":
            return "payguard_unknown_payer"
        payer = normalize_address(payer)
        pid = payment_id(payload)

        request = context.transport_context.request
        tx_data = {
            "timestamp": datetime.now(timezone.utc),
            "sender": payer,
            "receiver": context.requirements.pay_to,
            "amount_usd": int(context.requirements.amount) / 10**USDC_DECIMALS,
            "endpoint": f"{request.method} {request.path}"[:256],
            "method": request.method,
            "network": self.network,
        }

        async with sender_lock(payer):
            known = await find_counted(pid)
            if known and known.method == "SIGN":
                # Signed by one of our managed wallets, so it was already approved and booked
                return await self._adopt(known.id, tx_data)
            if known:
                return "payguard_payment_already_used"
            details = _open_settlement(pid, payer, payload, context.requirements.asset)
            denial = await decide_and_record(
                self.orchestrator, tx_data, pid, rows=[details] if details else []
            )
        if denial:
            logger.info("Blocked payment %s: %s", pid, denial)
        return "payguard_blocked" if denial else None

    @staticmethod
    async def _adopt(row_id: int, tx_data: dict) -> str | None:
        async with async_session() as session:
            status = await session.scalar(
                select(AgentProfile.status).where(AgentProfile.address == tx_data["sender"])
            )
            if status not in (None, "active") or await payments_stopped():
                return "payguard_blocked"
            adopted = await session.execute(
                update(Transaction)
                .where(
                    Transaction.id == row_id,
                    Transaction.method == "SIGN",
                    Transaction.status == "pending",
                )
                .values(method=tx_data["method"], endpoint=tx_data["endpoint"])
            )
            await session.commit()
        return None if adopted.rowcount else "payguard_payment_already_used"

    async def _release(self, context) -> None:
        payer = normalize_address(extract_payer_from_payload(context.payment_payload))
        try:
            async with async_session() as session:
                if await session.get(AgentWallet, payer):
                    # The agent still holds a valid signature and could submit it itself, so
                    # the budget is only freed once that expires (reconcile.py)
                    return
            await close_payment(payment_id(context.payment_payload), "failed")
        except Exception:
            logger.exception("Could not release payment; row stays pending")


def _open_settlement(pid: str, payer: str, payload, asset: str) -> OpenSettlement | None:
    auth = payload.payload.get("authorization")
    if not auth:
        return None
    return OpenSettlement(
        pid=pid,
        payer=payer,
        nonce=auth["nonce"].removeprefix("0x"),
        valid_before=min(int(auth["validBefore"]), 2**62),
        asset=asset,
    )
