"""
Auditor Agent — autonomous compliance auditor powered by LLM analysis.
Reviews flagged transactions, generates narrative reports, stores audit trail.
"""

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, desc, func, select

from db.database import async_session
from db.models import COUNTED_STATUSES, AgentProfile, AuditReport, PolicyViolation, Transaction
from engine.llm_analyzer import (
    LLM_AUDIT_TIMEOUT,
    RISK_LEVELS,
    LLMAnalyzer,
    logger,
    parse_llm_json,
)

# Blocked and failed payments moved no money
SPENT = case((Transaction.status.in_(COUNTED_STATUSES), Transaction.amount_usd), else_=0.0)

AUDIT_PROMPT = """You are PayGuard's Compliance Auditor, reviewing AI agent payment activity.

Analyze the following data and produce a compliance audit report.

{data}

Respond ONLY with valid JSON:
{{
    "risk_level": "low" | "medium" | "high" | "critical",
    "summary": "2-3 sentence executive summary",
    "findings": ["finding 1", "finding 2", ...],
    "recommendations": ["recommendation 1", "recommendation 2", ...],
    "compliance_score": 0 to 100
}}"""


class AuditorAgent:
    def __init__(self):
        self.llm = LLMAnalyzer()
        self.name = "AuditorAgent"

    async def run_system_audit(self, period_hours: int = 24) -> dict:
        now = datetime.now(timezone.utc)
        period_start = now - timedelta(hours=period_hours)

        async with async_session() as session:
            total = await session.execute(
                select(
                    func.count(Transaction.id),
                    func.coalesce(func.sum(SPENT), 0.0),
                ).where(Transaction.timestamp >= period_start)
            )
            total_row = total.one()

            flagged = await session.execute(
                select(func.count(Transaction.id)).where(
                    Transaction.flagged == 1,
                    Transaction.timestamp >= period_start,
                )
            )
            flagged_count = int(flagged.scalar())

            blocked = await session.execute(
                select(func.count(Transaction.id)).where(
                    Transaction.policy_decision == "block",
                    Transaction.timestamp >= period_start,
                )
            )
            blocked_count = int(blocked.scalar())

            violations = await session.execute(
                select(PolicyViolation)
                .where(PolicyViolation.timestamp >= period_start)
                .order_by(desc(PolicyViolation.timestamp))
                .limit(20)
            )
            violation_list = [
                {"rule": v.rule_name, "severity": v.severity, "desc": v.description}
                for v in violations.scalars().all()
            ]

            flagged_txs = await session.execute(
                select(Transaction)
                .where(Transaction.flagged == 1, Transaction.timestamp >= period_start)
                .order_by(desc(Transaction.anomaly_score))
                .limit(10)
            )
            top_flagged = [
                {
                    "sender": t.sender,
                    "endpoint": t.endpoint,
                    "amount": t.amount_usd,
                    "score": t.anomaly_score,
                    "decision": t.policy_decision,
                }
                for t in flagged_txs.scalars().all()
            ]

        audit_data = (
            f"Period: last {period_hours} hours\n"
            f"Total transactions: {total_row[0]}\n"
            f"Total volume: ${float(total_row[1]):.2f}\n"
            f"Flagged: {flagged_count}\n"
            f"Blocked: {blocked_count}\n"
            f"Violations: {json.dumps(violation_list)}\n"
            f"Top flagged: {json.dumps(top_flagged)}"
        )

        llm_result = await self._analyze(audit_data)

        report = AuditReport(
            report_type="system_audit",
            period_start=period_start,
            period_end=now,
            flagged_count=flagged_count,
            blocked_count=blocked_count,
            total_transactions=int(total_row[0]),
            risk_level=llm_result.get("risk_level", "low"),
            summary=llm_result.get("summary", "Audit completed"),
            recommendations=json.dumps(llm_result.get("recommendations", [])),
            llm_analysis=json.dumps(llm_result),
        )

        async with async_session() as session:
            session.add(report)
            await session.commit()
            await session.refresh(report)

        return {
            "report_id": report.id,
            "report_type": "system_audit",
            "period": f"last {period_hours}h",
            "stats": {
                "total_transactions": int(total_row[0]),
                "total_volume_usd": round(float(total_row[1]), 4),
                "flagged": flagged_count,
                "blocked": blocked_count,
            },
            "analysis": llm_result,
            "generated_at": now.isoformat(),
        }

    async def audit_agent(self, address: str, period_hours: int = 24) -> dict:
        now = datetime.now(timezone.utc)
        period_start = now - timedelta(hours=period_hours)

        async with async_session() as session:
            profile = await session.execute(
                select(AgentProfile).where(func.lower(AgentProfile.address) == address.lower())
            )
            agent = profile.scalar_one_or_none()

            stats = await session.execute(
                select(
                    func.count(Transaction.id),
                    func.coalesce(func.sum(SPENT), 0.0),
                    func.coalesce(func.avg(Transaction.anomaly_score), 0.0),
                    func.coalesce(func.max(Transaction.anomaly_score), 0.0),
                ).where(
                    Transaction.sender == address,
                    Transaction.timestamp >= period_start,
                )
            )
            stats_row = stats.one()

            flagged = await session.execute(
                select(func.count(Transaction.id)).where(
                    Transaction.sender == address,
                    Transaction.flagged == 1,
                    Transaction.timestamp >= period_start,
                )
            )
            flagged_count = int(flagged.scalar())

            blocked = await session.execute(
                select(func.count(Transaction.id)).where(
                    Transaction.sender == address,
                    Transaction.policy_decision == "block",
                    Transaction.timestamp >= period_start,
                )
            )
            blocked_count = int(blocked.scalar())

            violations = await session.execute(
                select(PolicyViolation)
                .where(
                    PolicyViolation.agent_address == address,
                    PolicyViolation.timestamp >= period_start,
                )
                .order_by(desc(PolicyViolation.timestamp))
                .limit(10)
            )
            violation_list = [
                {"rule": v.rule_name, "severity": v.severity, "desc": v.description}
                for v in violations.scalars().all()
            ]

        audit_data = (
            f"Agent: {agent.name if agent else 'unknown'} ({address})\n"
            f"Status: {agent.status if agent else 'unknown'}\n"
            f"Period: last {period_hours} hours\n"
            f"Transactions: {stats_row[0]}, Volume: ${float(stats_row[1]):.4f}\n"
            f"Avg anomaly score: {float(stats_row[2]):.3f}, Max: {float(stats_row[3]):.3f}\n"
            f"Flagged: {flagged_count}\n"
            f"Blocked: {blocked_count}\n"
            f"Violations: {json.dumps(violation_list)}"
        )

        llm_result = await self._analyze(audit_data)

        report = AuditReport(
            report_type="agent_audit",
            agent_address=address,
            period_start=period_start,
            period_end=now,
            flagged_count=flagged_count,
            blocked_count=blocked_count,
            total_transactions=int(stats_row[0]),
            risk_level=llm_result.get("risk_level", "low"),
            summary=llm_result.get("summary", "Agent audit completed"),
            recommendations=json.dumps(llm_result.get("recommendations", [])),
            llm_analysis=json.dumps(llm_result),
        )

        async with async_session() as session:
            session.add(report)
            await session.commit()
            await session.refresh(report)

        return {
            "report_id": report.id,
            "report_type": "agent_audit",
            "agent": agent.name if agent else "unknown",
            "address": address,
            "period": f"last {period_hours}h",
            "stats": {
                "transactions": int(stats_row[0]),
                "volume_usd": round(float(stats_row[1]), 4),
                "avg_anomaly_score": round(float(stats_row[2]), 3),
                "flagged": flagged_count,
                "blocked": blocked_count,
            },
            "analysis": llm_result,
            "generated_at": now.isoformat(),
        }

    async def _analyze(self, data: str) -> dict:
        if self.llm.enabled:
            try:
                import httpx

                headers = {}
                if self.llm.model:
                    from engine.llm_analyzer import LLM_API_KEY, LLM_API_URL

                    if LLM_API_KEY:
                        headers["Authorization"] = f"Bearer {LLM_API_KEY}"

                    prompt = AUDIT_PROMPT.format(data=data)
                    async with httpx.AsyncClient(timeout=LLM_AUDIT_TIMEOUT) as client:
                        resp = await client.post(
                            f"{LLM_API_URL}/v1/chat/completions",
                            headers=headers,
                            json={
                                "model": self.llm.model,
                                "messages": [
                                    {"role": "system", "content": "You are a compliance auditor. Respond only with valid JSON."},
                                    {"role": "user", "content": prompt},
                                ],
                                "temperature": 0.1,
                                "max_tokens": 500,
                            },
                        )
                        resp.raise_for_status()
                        content = resp.json()["choices"][0]["message"]["content"]
                        result = parse_llm_json(content)
                        if not isinstance(result.get("summary"), str) or not isinstance(
                            result.get("recommendations", []), list
                        ):
                            raise ValueError("LLM audit does not match the expected schema")
                        result["model"] = self.llm.model
                        floor = self._mock_audit(data)["risk_level"]
                        if RISK_LEVELS.index(floor) > RISK_LEVELS.index(result["risk_level"]):
                            result["risk_level"] = floor
                        return result
            except Exception as e:
                logger.warning("LLM audit failed, using deterministic rules: %r", e)

        return self._mock_audit(data)

    def _mock_audit(self, data: str) -> dict:
        flagged = 0
        blocked = 0
        for line in data.split("\n"):
            if line.startswith("Flagged:"):
                try:
                    flagged = int(line.split(":")[1].strip())
                except ValueError:
                    pass
            if line.startswith("Blocked:"):
                try:
                    blocked = int(line.split(":")[1].strip())
                except ValueError:
                    pass

        if flagged > 10 or blocked > 5:
            risk, score = "high", 35
        elif flagged > 0 or blocked > 0:
            risk, score = "medium", 65
        else:
            risk, score = "low", 95

        findings = []
        if flagged > 0:
            findings.append(f"{flagged} transactions flagged for anomalous behavior")
        if blocked > 0:
            findings.append(f"{blocked} transactions blocked by policy engine")
        if not findings:
            findings.append("No anomalous activity detected in audit period")

        recommendations = []
        if risk == "high":
            recommendations.extend([
                "Review and potentially freeze agents with repeated violations",
                "Tighten velocity limits for affected endpoints",
                "Enable real-time alerting for critical violations",
            ])
        elif risk == "medium":
            recommendations.extend([
                "Monitor flagged agents for continued anomalous behavior",
                "Review policy thresholds for false positive rate",
            ])
        else:
            recommendations.append("Continue standard monitoring — no action required")

        return {
            "risk_level": risk,
            "summary": f"Audit complete. Risk level: {risk}. {findings[0]}.",
            "findings": findings,
            "recommendations": recommendations,
            "compliance_score": score,
            "model": "mock-deterministic",
        }
