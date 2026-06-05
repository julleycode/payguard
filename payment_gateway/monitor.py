"""
Transaction monitor — captures X402 payments via server hooks.
Logs to DB, evaluates through PayGuard orchestrator, pushes SSE events.
"""

import base64
import json
from datetime import datetime, timezone

from sqlalchemy import select

from db.database import async_session
from db.models import AgentProfile, Transaction


def extract_payer_from_payload(payment_payload) -> str:
    """Extract payer address from x402 PaymentPayload."""
    try:
        inner = payment_payload.payload
        auth = inner.get("authorization", {})
        addr = auth.get("from_address") or auth.get("from") or auth.get("fromAddress")
        if addr:
            return addr
    except (AttributeError, TypeError):
        pass
    return "unknown"


def extract_payer_from_header(header_value: str) -> str:
    """Extract payer address from PAYMENT-SIGNATURE header (base64 JSON)."""
    try:
        decoded = base64.b64decode(header_value).decode("utf-8")
        data = json.loads(decoded)
        payload = data.get("payload", {})
        auth = payload.get("authorization", {})
        return auth.get("from_address", auth.get("from", "unknown"))
    except Exception:
        return "unknown"


async def log_transaction(tx_data: dict) -> int | None:
    """Write transaction to DB, update agent profile. Returns the row ID."""
    async with async_session() as session:
        tx = Transaction(
            timestamp=tx_data["timestamp"],
            sender=tx_data["sender"],
            receiver=tx_data["receiver"],
            amount_usd=tx_data["amount_usd"],
            endpoint=tx_data["endpoint"],
            method=tx_data["method"],
            status=tx_data["status"],
            tx_hash=tx_data.get("tx_hash"),
            network=tx_data["network"],
            policy_decision=tx_data.get("policy_decision"),
            anomaly_score=tx_data.get("anomaly_score"),
            flagged=tx_data.get("flagged", 0),
        )
        session.add(tx)

        result = await session.execute(
            select(AgentProfile).where(AgentProfile.address == tx_data["sender"])
        )
        profile = result.scalar_one_or_none()
        if profile:
            profile.total_spent += tx_data["amount_usd"]
            profile.total_transactions += 1

        await session.commit()
        await session.refresh(tx)
        return tx.id
