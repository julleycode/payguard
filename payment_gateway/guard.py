"""
Payment guard: decides on every X402 payment BEFORE it settles.

Flow per payment:
  1. after_verify  - the signature is valid, so the payer is known. Evaluate, then store
                     the row as "pending" (which reserves the spend) or "blocked".
                     Blocked payments are aborted: no handler runs, no money moves.
  2. after_settle  - mark the row "settled" and store the transaction hash.
  3. cancel/failure - mark the row "failed" and release the reserved spend.

Any internal error denies the payment. The per-agent lock is in-process, so run a single
server process (see README, "Running in production").
"""

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timezone
from weakref import WeakValueDictionary

from sqlalchemy import func, select, update
from x402 import AbortResult

from agents.orchestrator import PayGuardOrchestrator
from db.database import async_session
from db.models import COUNTED_STATUSES, AgentProfile, Transaction
from payment_gateway.monitor import extract_payer_from_payload, normalize_address

logger = logging.getLogger("payguard.guard")

USDC_DECIMALS = 6


def payment_id(payment_payload) -> str:
    """Stable ID of a signed payment: same authorization, same ID, whatever its encoding."""
    inner = payment_payload.payload
    auth = inner.get("authorization") or {}
    nonce = auth.get("nonce")
    if nonce:
        payer = extract_payer_from_payload(payment_payload)
        key = f"{payer}:{nonce}".lower()
    else:
        key = json.dumps(inner, sort_keys=True, default=str)
    return "0x" + hashlib.sha256(key.encode()).hexdigest()


class PaymentGuard:
    def __init__(self, orchestrator: PayGuardOrchestrator, network: str):
        self.orchestrator = orchestrator
        self.network = network
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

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
        try:
            pid = payment_id(context.payment_payload)
            async with async_session() as session:
                tx = await self._pending(session, pid)
                if tx is None:
                    logger.error("Settled payment %s has no pending row", pid)
                    return
                tx.status = "settled"
                tx.tx_hash = context.result.transaction or pid
                await session.execute(
                    update(AgentProfile)
                    .where(func.lower(AgentProfile.address) == tx.sender.lower())
                    .values(
                        total_spent=func.coalesce(AgentProfile.total_spent, 0) + tx.amount_usd,
                        total_transactions=func.coalesce(AgentProfile.total_transactions, 0) + 1,
                    )
                )
                await session.commit()
        except Exception:
            logger.exception("Could not record settlement; row stays pending")

    async def on_settle_failure(self, context) -> None:
        # Without a structured result (timeout, bad gateway) the transfer may still have
        # gone through, so the row stays pending and keeps counting towards the caps.
        if context.result is not None:
            await self._release(context)
        else:
            logger.error(
                "Settlement outcome unknown for %s: %r",
                payment_id(context.payment_payload),
                context.error,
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

        lock = self._locks.setdefault(payer, asyncio.Lock())
        async with lock:
            async with async_session() as session:
                seen = await session.execute(
                    select(Transaction.id)
                    .where(
                        Transaction.tx_hash == pid,
                        Transaction.status.in_(COUNTED_STATUSES),
                    )
                    .limit(1)
                )
                if seen.first():
                    return "payguard_payment_already_used"

            evaluation = await self.orchestrator.evaluate_transaction(tx_data)
            blocked = evaluation["final_decision"] == "block"
            reason = evaluation["policy"]["reason"]
            if blocked and evaluation["policy"]["decision"] != "block":
                reason = f"Anomaly detection: {', '.join(evaluation['anomaly']['flags'])}"

            async with async_session() as session:
                session.add(
                    Transaction(
                        **tx_data,
                        status="blocked" if blocked else "pending",
                        tx_hash=pid,
                        policy_decision=(
                            "block" if blocked else evaluation["policy"]["decision"]
                        ),
                        policy_reason=reason,
                        anomaly_score=evaluation["anomaly"]["score"],
                        flagged=0 if evaluation["final_decision"] == "allow" else 1,
                    )
                )
                await session.commit()

        return "payguard_blocked" if blocked else None

    async def _pending(self, session, pid: str) -> Transaction | None:
        result = await session.execute(
            select(Transaction)
            .where(Transaction.tx_hash == pid, Transaction.status == "pending")
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def _release(self, context) -> None:
        try:
            async with async_session() as session:
                tx = await self._pending(session, payment_id(context.payment_payload))
                if tx:
                    tx.status = "failed"
                    await session.commit()
        except Exception:
            logger.exception("Could not release payment; row stays pending")
