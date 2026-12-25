"""
Dashboard API routes. Serves data to the frontend dashboard.
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select
from sse_starlette.sse import EventSourceResponse

from agents.auditor_agent import AuditorAgent
from agents.orchestrator import PayGuardOrchestrator
from api import events
from api.auth import require_api_key
from db.database import SERVERLESS, async_session
from db.models import (
    COUNTED_STATUSES,
    AgentProfile,
    AgentWallet,
    AuditReport,
    PolicyViolation,
    Transaction,
)
from engine.reporter import AuditReporter
from payment_gateway.monitor import normalize_address

router = APIRouter(prefix="/dashboard", dependencies=[Depends(require_api_key)])

orchestrator = PayGuardOrchestrator()
reporter = AuditReporter()
auditor = AuditorAgent()

orchestrator.on_event(events.publish)


# --- Real-time Stream ---


@router.get("/stream")
async def event_stream():
    if SERVERLESS:
        return Response(status_code=204)  # tells the browser not to try again

    async def generate():
        queue: asyncio.Queue = asyncio.Queue(maxsize=events.MAX_QUEUED_EVENTS)
        events.subscribers.add(queue)
        try:
            # Proxies hold back the headers until the first byte, so send one right away
            yield {"comment": "connected"}
            while True:
                yield {"event": "transaction", "data": await queue.get()}
        finally:
            events.subscribers.discard(queue)

    return EventSourceResponse(generate())


# --- Transactions ---


@router.get("/transactions")
async def list_transactions(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=2**31),
    agent: str | None = None,
    flagged_only: bool = False,
):
    async with async_session() as session:
        query = select(Transaction).order_by(desc(Transaction.timestamp))

        if agent:
            query = query.where(Transaction.sender == normalize_address(agent))
        if flagged_only:
            query = query.where(Transaction.flagged == 1)

        query = query.offset(offset).limit(limit)
        result = await session.execute(query)
        txs = result.scalars().all()

    return [
        {
            "id": tx.id,
            "timestamp": tx.timestamp.isoformat() if tx.timestamp else None,
            "sender": tx.sender,
            "receiver": tx.receiver,
            "amount_usd": tx.amount_usd,
            "endpoint": tx.endpoint,
            "method": tx.method,
            "status": tx.status,
            "policy_decision": tx.policy_decision,
            "anomaly_score": tx.anomaly_score,
            "flagged": bool(tx.flagged),
            "policy_reason": tx.policy_reason,
            "tx_hash": tx.tx_hash if tx.status == "settled" else None,
        }
        for tx in txs
    ]


# --- Agents ---


@router.get("/agents")
async def list_agents():
    async with async_session() as session:
        result = await session.execute(select(AgentProfile))
        agents = result.scalars().all()

        today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        spend = await session.execute(
            select(func.lower(Transaction.sender), func.sum(Transaction.amount_usd))
            .where(Transaction.timestamp >= today, Transaction.status.in_(COUNTED_STATUSES))
            .group_by(func.lower(Transaction.sender))
        )
        spent_today = dict(spend.all())
        wallets = {w.address: w for w in await session.scalars(select(AgentWallet))}

    return [
        {
            "address": a.address,
            "name": a.name,
            "status": a.status,
            "daily_cap": a.daily_cap,
            "max_per_tx": a.max_per_tx,
            "spent_today": round(spent_today.get(a.address.lower(), 0.0), 6),
            "total_spent": a.total_spent,
            "total_transactions": a.total_transactions,
            "managed": a.address in wallets,
            "recipients": wallets[a.address].recipients if a.address in wallets else None,
            "contracts": wallets[a.address].contracts if a.address in wallets else None,
            "approve_above": wallets[a.address].approve_above if a.address in wallets else None,
        }
        for a in agents
    ]


@router.get("/agents/{address}/report")
async def agent_report(address: str):
    return await reporter.agent_summary(normalize_address(address))


# --- Violations ---


@router.get("/violations")
async def list_violations(limit: int = Query(50, ge=1, le=200)):
    async with async_session() as session:
        result = await session.execute(
            select(PolicyViolation).order_by(desc(PolicyViolation.timestamp)).limit(limit)
        )
        violations = result.scalars().all()

    return [
        {
            "id": v.id,
            "timestamp": v.timestamp.isoformat() if v.timestamp else None,
            "rule_name": v.rule_name,
            "severity": v.severity,
            "description": v.description,
            "agent_address": v.agent_address,
        }
        for v in violations
    ]


# --- System Stats ---


@router.get("/stats")
async def system_stats():
    return await reporter.system_report()


# --- Timeline (for charts) ---


@router.get("/timeline")
async def transaction_timeline(hours: int = Query(24, ge=1, le=168)):
    now = datetime.now(timezone.utc)
    start = now - timedelta(hours=hours)

    bucket_minutes = max(5, hours * 60 // 48)

    async with async_session() as session:
        result = await session.execute(
            select(Transaction)
            .where(Transaction.timestamp >= start)
            .order_by(Transaction.timestamp)
        )
        txs = result.scalars().all()

    buckets: dict[str, dict] = {}
    for tx in txs:
        epoch = int(tx.timestamp.timestamp())
        bucket_ts = datetime.fromtimestamp(epoch - epoch % (bucket_minutes * 60), timezone.utc)
        key = bucket_ts.isoformat()
        if key not in buckets:
            buckets[key] = {"timestamp": key, "total": 0, "flagged": 0, "blocked": 0, "passed": 0, "volume": 0.0, "avg_score": 0.0, "_scores": []}
        b = buckets[key]
        b["total"] += 1
        if tx.status in COUNTED_STATUSES:
            b["volume"] += tx.amount_usd
            b["passed"] += 1
        if tx.flagged:
            b["flagged"] += 1
        if tx.policy_decision == "block":
            b["blocked"] += 1
        if tx.anomaly_score is not None:
            b["_scores"].append(tx.anomaly_score)

    timeline = []
    for b in buckets.values():
        scores = b.pop("_scores")
        b["avg_score"] = round(sum(scores) / len(scores), 3) if scores else 0
        b["volume"] = round(b["volume"], 4)
        timeline.append(b)

    return sorted(timeline, key=lambda x: x["timestamp"])


# --- Audit Reports ---


@router.post("/audit/run")
async def trigger_audit(period_hours: int = Query(24, ge=1, le=8760)):
    result = await auditor.run_system_audit(period_hours=period_hours)
    return result


@router.post("/audit/agent/{address}")
async def trigger_agent_audit(address: str, period_hours: int = Query(24, ge=1, le=8760)):
    result = await auditor.audit_agent(normalize_address(address), period_hours=period_hours)
    return result


@router.get("/audit/reports")
async def list_audit_reports(limit: int = Query(20, ge=1, le=50)):
    async with async_session() as session:
        result = await session.execute(
            select(AuditReport).order_by(desc(AuditReport.timestamp)).limit(limit)
        )
        reports = result.scalars().all()

    return [
        {
            "id": r.id,
            "timestamp": r.timestamp.isoformat() if r.timestamp else None,
            "report_type": r.report_type,
            "agent_address": r.agent_address,
            "risk_level": r.risk_level,
            "total_transactions": r.total_transactions,
            "flagged_count": r.flagged_count,
            "blocked_count": r.blocked_count,
            "summary": r.summary,
            "recommendations": json.loads(r.recommendations) if r.recommendations else [],
            "llm_analysis": json.loads(r.llm_analysis) if r.llm_analysis else {},
        }
        for r in reports
    ]


# --- Evaluate (manual trigger for demo) ---


# PostgreSQL cannot store NUL, and control characters have no place in these fields
PRINTABLE = r"^[^\x00-\x1f\x7f]*$"


class EvaluateRequest(BaseModel):
    sender: str = Field(min_length=1, max_length=42, pattern=PRINTABLE)
    receiver: str = Field("", max_length=42, pattern=PRINTABLE)
    amount_usd: float = Field(ge=0, allow_inf_nan=False, strict=True)
    endpoint: str = Field(min_length=1, max_length=256, pattern=PRINTABLE)
    method: str = Field("GET", max_length=10, pattern=PRINTABLE)
    timestamp: datetime | None = None

    def to_transaction(self) -> dict:
        ts = self.timestamp or datetime.now(timezone.utc)
        return {
            **self.model_dump(),
            "sender": normalize_address(self.sender),
            "timestamp": ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc),
        }


@router.post("/evaluate")
async def evaluate_transaction(request: EvaluateRequest):
    """Dry run: scores a hypothetical payment. Nothing is paid or added to history."""
    return await orchestrator.evaluate_transaction(request.to_transaction())
