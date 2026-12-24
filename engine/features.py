"""Feature extraction for ML anomaly detection."""

import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, select

from db.database import async_session
from db.models import COUNTED_STATUSES, Transaction

# Inputs of the ML model. They leave out how old an agent is and what its
# endpoints cost. New endpoints and off-hours are handled by the statistical layer.
FEATURE_NAMES = [
    "velocity_1h",
    "velocity_15m",
    "velocity_5m",
    "velocity_vs_baseline",
    "amount_ratio",
    "amount_vs_max",
]

BASELINE_DAYS = 7


class FeatureExtractor:
    async def extract(self, tx_data: dict) -> dict:
        """Describe a payment using only what was known just before it."""
        sender = tx_data["sender"]
        endpoint = tx_data["endpoint"]
        amount = tx_data["amount_usd"]
        ts = tx_data.get("timestamp") or datetime.now(timezone.utc)
        if isinstance(ts, str):
            ts = datetime.fromisoformat(ts)
        ts = ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)

        def since(**delta):
            return func.count(case((Transaction.timestamp >= ts - timedelta(**delta), 1)))

        past = (
            Transaction.sender == sender,
            Transaction.status.in_(COUNTED_STATUSES),
            Transaction.timestamp < ts,
        )
        async with async_session() as session:
            result = await session.execute(
                select(
                    since(hours=1),
                    since(minutes=15),
                    since(minutes=5),
                    since(days=BASELINE_DAYS),
                    func.count(Transaction.id),
                    func.count(func.distinct(Transaction.endpoint)),
                    func.min(Transaction.timestamp),
                ).where(*past)
            )
            v1h, v15m, v5m, week, total_tx, unique_endpoints, first_seen = result.one()

            result = await session.execute(
                select(
                    func.count(Transaction.id),
                    func.avg(Transaction.amount_usd),
                    func.max(Transaction.amount_usd),
                ).where(*past, Transaction.endpoint == endpoint)
            )
            endpoint_count, avg_amount, max_amount = result.one()

        # Usual calls per hour, over the time this agent has actually existed. The floor of
        # one per hour keeps a few calls from a quiet agent from looking like a burst.
        hours_known = 0.0
        if first_seen is not None:
            hours_known = min((ts - first_seen).total_seconds() / 3600, BASELINE_DAYS * 24)
        usual = max((week - v1h) / max(hours_known - 1, 1), 1.0)

        return {
            "velocity_1h": v1h,
            "velocity_15m": v15m,
            "velocity_5m": v5m,
            "velocity_vs_baseline": v1h / usual,
            "amount_usd": amount,
            "amount_ratio": amount / avg_amount if avg_amount else 1.0,
            "amount_vs_max": amount / max_amount if max_amount else 1.0,
            "total_tx_history": total_tx,
            "endpoint_frequency": endpoint_count,
            "unique_endpoints": unique_endpoints,
            "is_new_endpoint": 1 if endpoint_count == 0 else 0,
            "hour_of_day": ts.hour,
            "day_of_week": ts.weekday(),
            "is_off_hours": 1 if (ts.hour >= 22 or ts.hour < 6) else 0,
        }


def features_to_vector(features: dict) -> list[float]:
    """Model input. Log scale, because a 50x jump matters and 1.0x vs 1.1x does not."""
    return [math.log1p(float(features[name])) for name in FEATURE_NAMES]
