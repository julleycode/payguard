"""Feature extraction for ML anomaly detection."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from db.database import async_session
from db.models import COUNTED_STATUSES, Transaction

FEATURE_NAMES = [
    "velocity_1h",
    "velocity_15m",
    "velocity_5m",
    "amount_usd",
    "amount_ratio",
    "amount_vs_max",
    "total_tx_history",
    "endpoint_frequency",
    "unique_endpoints",
    "is_new_endpoint",
    "hour_of_day",
    "day_of_week",
    "is_off_hours",
]


class FeatureExtractor:
    async def extract(self, tx_data: dict) -> dict:
        sender = tx_data["sender"]
        endpoint = tx_data["endpoint"]
        amount = tx_data["amount_usd"]
        ts = tx_data.get("timestamp", datetime.now(timezone.utc))
        if isinstance(ts, str):
            ts = datetime.fromisoformat(ts)
        if isinstance(ts, datetime) and ts.tzinfo is not None:
            ts = ts.astimezone(timezone.utc)

        ref_time = ts if isinstance(ts, datetime) else datetime.now(timezone.utc)

        async with async_session() as session:
            counts = {}
            for label, hours in [("1h", 1), ("15m", 0.25), ("5m", 1 / 12)]:
                cutoff = ref_time - timedelta(hours=hours)
                result = await session.execute(
                    select(func.count(Transaction.id)).where(
                        Transaction.sender == sender,
                        Transaction.status.in_(COUNTED_STATUSES),
                        Transaction.timestamp >= cutoff,
                        Transaction.timestamp <= ref_time,
                    )
                )
                counts[f"velocity_{label}"] = int(result.scalar())

            result = await session.execute(
                select(
                    func.avg(Transaction.amount_usd),
                    func.max(Transaction.amount_usd),
                    func.count(Transaction.id),
                ).where(
                    Transaction.sender == sender,
                    Transaction.status.in_(COUNTED_STATUSES),
                )
            )
            row = result.one()
            avg_amount = float(row[0] or 0)
            max_amount = float(row[1] or 0)
            total_tx = int(row[2] or 0)

            result = await session.execute(
                select(func.count(Transaction.id)).where(
                    Transaction.sender == sender,
                    Transaction.status.in_(COUNTED_STATUSES),
                    Transaction.endpoint == endpoint,
                )
            )
            endpoint_count = int(result.scalar())

            result = await session.execute(
                select(func.count(func.distinct(Transaction.endpoint))).where(
                    Transaction.sender == sender,
                    Transaction.status.in_(COUNTED_STATUSES),
                )
            )
            unique_endpoints = int(result.scalar())

        hour = ts.hour if isinstance(ts, datetime) else 12
        day_of_week = ts.weekday() if isinstance(ts, datetime) else 0

        return {
            "velocity_1h": counts["velocity_1h"],
            "velocity_15m": counts["velocity_15m"],
            "velocity_5m": counts["velocity_5m"],
            "amount_usd": amount,
            "amount_ratio": amount / avg_amount if avg_amount > 0 else 1.0,
            "amount_vs_max": amount / max_amount if max_amount > 0 else 1.0,
            "total_tx_history": total_tx,
            "endpoint_frequency": endpoint_count,
            "unique_endpoints": unique_endpoints,
            "is_new_endpoint": 1 if endpoint_count == 0 else 0,
            "hour_of_day": hour,
            "day_of_week": day_of_week,
            "is_off_hours": 1 if (hour >= 22 or hour < 6) else 0,
        }


def features_to_vector(features: dict) -> list[float]:
    return [float(features.get(f, 0)) for f in FEATURE_NAMES]
