"""
Audit report generation. Creates compliance-ready summaries of agent activity.
"""

from datetime import datetime, timezone

from sqlalchemy import case, func, select

from db.database import async_session
from db.models import COUNTED_STATUSES, AgentProfile, PolicyViolation, Transaction

# Blocked and failed payments moved no money
SPENT = case((Transaction.status.in_(COUNTED_STATUSES), Transaction.amount_usd), else_=0.0)


class AuditReporter:
    async def agent_summary(self, agent_address: str) -> dict:
        now = datetime.now(timezone.utc)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        async with async_session() as session:
            profile = await session.execute(
                select(AgentProfile).where(func.lower(AgentProfile.address) == agent_address.lower())
            )
            agent = profile.scalar_one_or_none()

            daily_tx = await session.execute(
                select(
                    func.count(Transaction.id),
                    func.coalesce(func.sum(SPENT), 0.0),
                ).where(
                    Transaction.sender == agent_address,
                    Transaction.timestamp >= today_start,
                )
            )
            tx_row = daily_tx.one()

            violations = await session.execute(
                select(func.count(PolicyViolation.id)).where(
                    PolicyViolation.agent_address == agent_address,
                    PolicyViolation.timestamp >= today_start,
                )
            )
            violation_count = int(violations.scalar())

            flagged = await session.execute(
                select(func.count(Transaction.id)).where(
                    Transaction.sender == agent_address,
                    Transaction.flagged == 1,
                    Transaction.timestamp >= today_start,
                )
            )
            flagged_count = int(flagged.scalar())

        return {
            "agent": agent.name if agent else "unknown",
            "address": agent_address,
            "status": agent.status if agent else "unknown",
            "daily": {
                "transactions": int(tx_row[0]),
                "spend_usd": round(float(tx_row[1]), 4),
                "violations": violation_count,
                "flagged": flagged_count,
            },
            "lifetime": {
                "total_spent": agent.total_spent if agent else 0,
                "total_transactions": agent.total_transactions if agent else 0,
            },
            "generated_at": now.isoformat(),
        }

    async def system_report(self) -> dict:
        now = datetime.now(timezone.utc)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        async with async_session() as session:
            total = await session.execute(
                select(
                    func.count(Transaction.id),
                    func.coalesce(func.sum(SPENT), 0.0),
                ).where(Transaction.timestamp >= today_start)
            )
            total_row = total.one()

            blocked = await session.execute(
                select(
                    func.count(Transaction.id),
                    func.coalesce(func.sum(Transaction.amount_usd), 0.0),
                ).where(
                    Transaction.policy_decision == "block",
                    Transaction.timestamp >= today_start,
                )
            )
            blocked_count, blocked_usd = blocked.one()

            flagged = await session.execute(
                select(func.count(Transaction.id)).where(
                    Transaction.flagged == 1,
                    Transaction.timestamp >= today_start,
                )
            )
            flagged_count = int(flagged.scalar())

            violations = await session.execute(
                select(func.count(PolicyViolation.id)).where(
                    PolicyViolation.timestamp >= today_start,
                )
            )
            violation_count = int(violations.scalar())

            agents = await session.execute(
                select(
                    Transaction.sender,
                    func.count(Transaction.id).label("tx_count"),
                    func.sum(SPENT).label("total_spend"),
                )
                .where(Transaction.timestamp >= today_start)
                .group_by(Transaction.sender)
            )
            agent_breakdown = [
                {"address": r[0], "transactions": r[1], "spend_usd": round(float(r[2]), 4)}
                for r in agents.all()
            ]

        return {
            "period": "today",
            "from": today_start.isoformat(),
            "to": now.isoformat(),
            "total_transactions": int(total_row[0]),
            "blocked_volume_usd": round(blocked_usd, 4),
            "total_volume_usd": round(float(total_row[1]), 4),
            "blocked_transactions": blocked_count,
            "flagged_transactions": flagged_count,
            "total_violations": violation_count,
            "agents": agent_breakdown,
            "generated_at": now.isoformat(),
        }
