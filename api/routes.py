"""
Dashboard API routes. Serves data to the frontend dashboard.
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Query
from sqlalchemy import desc, func, select
from sse_starlette.sse import EventSourceResponse

from agents.auditor_agent import AuditorAgent
from agents.orchestrator import PayGuardOrchestrator
from db.database import async_session
from db.models import AgentProfile, AuditReport, PolicyViolation, Transaction
from engine.reporter import AuditReporter

router = APIRouter(prefix="/dashboard")

orchestrator = PayGuardOrchestrator()
reporter = AuditReporter()
auditor = AuditorAgent()

_event_queue: asyncio.Queue = asyncio.Queue()


async def _push_event(event: dict):
    await _event_queue.put(event)


orchestrator.on_event(_push_event)


# --- Real-time Stream ---


@router.get("/stream")
async def event_stream():
    async def generate():
        while True:
            event = await _event_queue.get()
            yield {"event": "transaction", "data": json.dumps(event, default=str)}

    return EventSourceResponse(generate())


# --- Transactions ---


@router.get("/transactions")
async def list_transactions(
    limit: int = Query(50, le=200),
    offset: int = 0,
    agent: str | None = None,
    flagged_only: bool = False,
):
    async with async_session() as session:
        query = select(Transaction).order_by(desc(Transaction.timestamp))

        if agent:
            query = query.where(Transaction.sender == agent)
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
            "tx_hash": tx.tx_hash,
        }
        for tx in txs
    ]


# --- Agents ---


@router.get("/agents")
async def list_agents():
    async with async_session() as session:
        result = await session.execute(select(AgentProfile))
        agents = result.scalars().all()

    return [
        {
            "address": a.address,
            "name": a.name,
            "status": a.status,
            "daily_cap": a.daily_cap,
            "max_per_tx": a.max_per_tx,
            "total_spent": a.total_spent,
            "total_transactions": a.total_transactions,
        }
        for a in agents
    ]


@router.get("/agents/{address}/report")
async def agent_report(address: str):
    return await reporter.agent_summary(address)


# --- Violations ---


@router.get("/violations")
async def list_violations(limit: int = Query(50, le=200)):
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
async def transaction_timeline(hours: int = Query(24, le=168)):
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
        bucket_ts = tx.timestamp.replace(
            minute=(tx.timestamp.minute // bucket_minutes) * bucket_minutes,
            second=0,
            microsecond=0,
        )
        key = bucket_ts.isoformat()
        if key not in buckets:
            buckets[key] = {"timestamp": key, "total": 0, "flagged": 0, "blocked": 0, "volume": 0.0, "avg_score": 0.0, "_scores": []}
        b = buckets[key]
        b["total"] += 1
        b["volume"] += tx.amount_usd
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
async def trigger_audit(period_hours: int = Query(24)):
    result = await auditor.run_system_audit(period_hours=period_hours)
    return result


@router.post("/audit/agent/{address}")
async def trigger_agent_audit(address: str, period_hours: int = Query(24)):
    result = await auditor.audit_agent(address, period_hours=period_hours)
    return result


@router.get("/audit/reports")
async def list_audit_reports(limit: int = Query(20, le=50)):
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


@router.post("/evaluate")
async def evaluate_transaction(tx_data: dict):
    if "timestamp" not in tx_data:
        tx_data["timestamp"] = datetime.now(timezone.utc)
    result = await orchestrator.evaluate_transaction(tx_data)
    return result
