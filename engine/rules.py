"""
Policy rules engine. Evaluates transactions against configurable rules.
Returns ALLOW / WARN / BLOCK decisions with reasons.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum

from sqlalchemy import func, select

from db.database import async_session
from db.models import COUNTED_STATUSES, AgentProfile, PolicyViolation, Setting, Transaction


class Decision(str, Enum):
    ALLOW = "allow"
    WARN = "warn"
    BLOCK = "block"


@dataclass
class PolicyResult:
    decision: Decision
    violations: list[dict] = field(default_factory=list)
    reason: str = ""


@dataclass
class PolicyRule:
    name: str
    check: str  # rule type identifier
    params: dict = field(default_factory=dict)
    action: Decision = Decision.BLOCK


DEFAULT_POLICIES: list[PolicyRule] = [
    PolicyRule(
        name="max_per_transaction",
        check="max_per_tx",
        params={"max_usd": 5.0},
        action=Decision.BLOCK,
    ),
    PolicyRule(
        name="daily_spending_cap",
        check="daily_cap",
        params={"max_usd": 100.0},
        action=Decision.BLOCK,
    ),
    PolicyRule(
        name="velocity_limit",
        check="velocity",
        params={"max_count": 50, "window_minutes": 60},
        action=Decision.WARN,
    ),
    PolicyRule(
        name="duplicate_detection",
        check="duplicate",
        params={"window_minutes": 1},
        action=Decision.WARN,
    ),
    PolicyRule(
        name="unknown_endpoint",
        check="approved_endpoints",
        params={
            "approved": [
                "GET /api/market-data",
                "GET /api/sentiment-analysis",
                "POST /api/generate-report",
            ]
        },
        action=Decision.BLOCK,
    ),
]


async def payments_stopped() -> bool:
    async with async_session() as session:
        return await session.get(Setting, "stopped") is not None


def violation(rule: str, detail: str) -> dict:
    """A blocking violation found outside the engine."""
    return {"rule": rule, "action": Decision.BLOCK.value, "detail": detail}


class PolicyEngine:
    def __init__(self, rules: list[PolicyRule] | None = None):
        self.rules = DEFAULT_POLICIES if rules is None else rules

    async def evaluate(self, tx_data: dict, found_before=()) -> PolicyResult:
        violations = list(found_before)
        if await payments_stopped():
            violations.append(violation("emergency_stop", "All payments are stopped"))
        profile = await self._get_profile(tx_data["sender"])

        if profile and profile.status != "active":
            violations.append(
                {
                    "rule": "agent_status",
                    "action": Decision.BLOCK.value,
                    "detail": f"Agent is {profile.status}",
                }
            )

        for rule in self.rules:
            violated = await self._check_rule(rule, tx_data, profile)
            if violated:
                violations.append(
                    {
                        "rule": rule.name,
                        "action": rule.action.value,
                        "detail": violated,
                    }
                )

        if not violations:
            return PolicyResult(decision=Decision.ALLOW, reason="All policies passed")

        worst = max(violations, key=lambda v: _severity(v["action"]))
        decision = Decision(worst["action"])
        reasons = "; ".join(f"[{v['rule']}] {v['detail']}" for v in violations)

        if decision == Decision.BLOCK or decision == Decision.WARN:
            await self._log_violations(violations, tx_data)

        return PolicyResult(decision=decision, violations=violations, reason=reasons)

    async def _get_profile(self, sender: str) -> AgentProfile | None:
        async with async_session() as session:
            result = await session.execute(
                select(AgentProfile)
                .where(func.lower(AgentProfile.address) == sender.lower())
                .limit(1)
            )
            return result.scalar_one_or_none()

    async def _check_rule(
        self, rule: PolicyRule, tx_data: dict, profile: AgentProfile | None = None
    ) -> str | None:
        check = rule.check
        params = rule.params
        # Limits on the agent's own profile replace the defaults
        if check in ("max_per_tx", "daily_cap") and profile:
            own_limit = getattr(profile, check)
            if own_limit is not None:
                params = {**params, "max_usd": own_limit}

        if check == "max_per_tx":
            if tx_data["amount_usd"] > params["max_usd"]:
                return f"Amount ${tx_data['amount_usd']:.2f} exceeds max ${params['max_usd']:.2f}"

        elif check == "daily_cap":
            daily_total = await self._get_daily_spend(tx_data["sender"])
            # Rounded so float noise in the sum cannot trip or dodge the cap
            if round(daily_total + tx_data["amount_usd"], 6) > params["max_usd"]:
                return f"Daily spend ${daily_total:.2f} + ${tx_data['amount_usd']:.2f} exceeds cap ${params['max_usd']:.2f}"

        elif check == "velocity":
            window = timedelta(minutes=params["window_minutes"])
            count = await self._get_tx_count(tx_data["sender"], window)
            if count >= params["max_count"]:
                return f"{count} transactions in {params['window_minutes']}min exceeds limit {params['max_count']}"

        elif check == "duplicate":
            window = timedelta(minutes=params["window_minutes"])
            is_dup = await self._check_duplicate(tx_data, window)
            if is_dup:
                return f"Duplicate transaction to {tx_data['endpoint']} within {params['window_minutes']}min"

        elif check == "approved_endpoints":
            if tx_data["endpoint"] not in params["approved"]:
                return f"Endpoint '{tx_data['endpoint']}' not in approved list"

        return None

    async def _get_daily_spend(self, sender: str) -> float:
        today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        async with async_session() as session:
            result = await session.execute(
                select(func.coalesce(func.sum(Transaction.amount_usd), 0.0)).where(
                    Transaction.sender == sender,
                    Transaction.timestamp >= today_start,
                    Transaction.status.in_(COUNTED_STATUSES),
                )
            )
            return float(result.scalar())

    async def _get_tx_count(self, sender: str, window: timedelta) -> int:
        cutoff = datetime.now(timezone.utc) - window
        async with async_session() as session:
            result = await session.execute(
                select(func.count(Transaction.id)).where(
                    Transaction.sender == sender,
                    Transaction.status.in_(COUNTED_STATUSES),
                    Transaction.timestamp >= cutoff,
                )
            )
            return int(result.scalar())

    async def _check_duplicate(self, tx_data: dict, window: timedelta) -> bool:
        cutoff = datetime.now(timezone.utc) - window
        async with async_session() as session:
            result = await session.execute(
                select(func.count(Transaction.id)).where(
                    Transaction.sender == tx_data["sender"],
                    Transaction.status.in_(COUNTED_STATUSES),
                    Transaction.endpoint == tx_data["endpoint"],
                    Transaction.timestamp >= cutoff,
                )
            )
            return int(result.scalar()) > 0

    async def _log_violations(self, violations: list[dict], tx_data: dict):
        async with async_session() as session:
            for v in violations:
                pv = PolicyViolation(
                    rule_name=v["rule"],
                    severity="critical" if v["action"] == "block" else "warning",
                    description=v["detail"],
                    agent_address=tx_data["sender"],
                )
                session.add(pv)
            await session.commit()


def _severity(action: str) -> int:
    return {"allow": 0, "warn": 1, "block": 2}.get(action, 0)
