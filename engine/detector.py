"""
Hybrid anomaly detection: statistical baseline + ML model + LLM deep analysis.
Statistical checks run always. ML scores when model is trained.
LLM analyzes flagged transactions for explainable risk assessment.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from db.database import async_session
from db.models import COUNTED_STATUSES, Transaction
from engine.features import FeatureExtractor
from engine.llm_analyzer import LLMAnalyzer
from engine.ml_scorer import MLAnomalyScorer


@dataclass
class AnomalyResult:
    score: float  # 0.0 (normal) to 1.0 (highly anomalous)
    flags: list[str]
    recommendation: str  # "allow" / "review" / "freeze"
    ml_score: float = -1.0
    llm_analysis: dict = field(default_factory=dict)
    features: dict = field(default_factory=dict)


class AnomalyDetector:
    """Three-layer anomaly detection: statistical + ML + LLM."""

    THRESHOLDS = {
        "velocity_zscore": 2.5,
        "amount_zscore": 3.0,
        "new_endpoint_penalty": 0.3,
        "off_hours_penalty": 0.15,
        "velocity_max_score": 0.75,
        "ml_max_score": 0.75,
        "review_threshold": 0.5,
        "freeze_threshold": 0.8,
    }

    def __init__(self):
        self.feature_extractor = FeatureExtractor()
        self.ml_scorer = MLAnomalyScorer()
        self.llm_analyzer = LLMAnalyzer()

    async def score(self, tx_data: dict) -> AnomalyResult:
        # --- Layer 1: Statistical checks ---
        stat_flags = []
        stat_scores = []

        velocity_score = await self._velocity_anomaly(tx_data)
        if velocity_score > 0:
            stat_flags.append(f"velocity_spike:{velocity_score:.2f}")
            stat_scores.append(velocity_score)

        amount_score = await self._amount_anomaly(tx_data)
        if amount_score > 0:
            stat_flags.append(f"amount_anomaly:{amount_score:.2f}")
            stat_scores.append(amount_score)

        endpoint_score = await self._new_endpoint_check(tx_data)
        if endpoint_score > 0:
            stat_flags.append("new_endpoint")
            stat_scores.append(endpoint_score)

        hour_score = self._off_hours_check(tx_data)
        if hour_score > 0:
            stat_flags.append("off_hours")
            stat_scores.append(hour_score)

        loop_score = await self._loop_detection(tx_data)
        if loop_score > 0:
            stat_flags.append(f"possible_loop:{loop_score:.2f}")
            stat_scores.append(loop_score)

        # The strongest signal decides. Averaging would let a weak extra flag, such as
        # off-hours, lower the score of a serious one.
        stat_score = max(stat_scores, default=0.0)
        if len(stat_scores) > 2:
            stat_score = min(1.0, stat_score * 1.3)

        # --- Layer 2: ML model ---
        features = await self.feature_extractor.extract(tx_data)
        ml_score = self.ml_scorer.score(features)

        # The model can send a payment to review but not block it alone: it is trained on
        # synthetic traffic, and blocking needs a reason that can be explained.
        final_score = max(stat_score, min(ml_score, self.THRESHOLDS["ml_max_score"]))

        all_flags = list(stat_flags)
        if ml_score >= 0.5:
            all_flags.append(f"ml_anomaly:{ml_score:.2f}")

        # --- Layer 3: LLM deep analysis for suspicious transactions ---
        llm_result = {}
        if final_score >= self.THRESHOLDS["review_threshold"] or len(all_flags) >= 2:
            llm_result = await self.llm_analyzer.analyze(tx_data, features, all_flags)
            if llm_result.get("recommended_action") == "freeze_agent":
                final_score = max(final_score, 0.9)
            elif llm_result.get("recommended_action") == "block":
                final_score = max(final_score, 0.7)

        if final_score >= self.THRESHOLDS["freeze_threshold"]:
            rec = "freeze"
        elif final_score >= self.THRESHOLDS["review_threshold"]:
            rec = "review"
        else:
            rec = "allow"

        return AnomalyResult(
            score=round(final_score, 3),
            flags=all_flags,
            recommendation=rec,
            ml_score=round(ml_score, 3) if ml_score >= 0 else -1.0,
            llm_analysis=llm_result,
            features=features,
        )

    # --- Statistical methods (unchanged from Day 1) ---

    async def _velocity_anomaly(self, tx_data: dict) -> float:
        sender = tx_data["sender"]
        now = datetime.now(timezone.utc)

        async with async_session() as session:
            recent = await session.execute(
                select(func.count(Transaction.id)).where(
                    Transaction.sender == sender,
                    Transaction.status.in_(COUNTED_STATUSES),
                    Transaction.timestamp >= now - timedelta(hours=1),
                )
            )
            recent_count = int(recent.scalar())

            baseline = await session.execute(
                select(func.count(Transaction.id)).where(
                    Transaction.sender == sender,
                    Transaction.status.in_(COUNTED_STATUSES),
                    Transaction.timestamp >= now - timedelta(days=7),
                    Transaction.timestamp < now - timedelta(hours=1),
                )
            )
            baseline_count = int(baseline.scalar())

        # A handful of calls is not a spike, however quiet the baseline was
        if baseline_count < 10 or recent_count < 10:
            return 0.0

        hourly_avg = baseline_count / (7 * 24)

        ratio = recent_count / hourly_avg
        if ratio > self.THRESHOLDS["velocity_zscore"]:
            # Busier than usual is worth a look; loops and hard caps do the blocking
            return min(self.THRESHOLDS["velocity_max_score"], (ratio - 1) / 5)
        return 0.0

    async def _amount_anomaly(self, tx_data: dict) -> float:
        sender = tx_data["sender"]
        endpoint = tx_data["endpoint"]
        amount = tx_data["amount_usd"]

        async with async_session() as session:
            result = await session.execute(
                select(
                    func.avg(Transaction.amount_usd),
                    func.max(Transaction.amount_usd),
                ).where(
                    Transaction.sender == sender,
                    Transaction.status.in_(COUNTED_STATUSES),
                    Transaction.endpoint == endpoint,
                )
            )
            row = result.one()
            avg_amount = row[0]

        if avg_amount is None or avg_amount == 0:
            return 0.0

        ratio = amount / avg_amount
        if ratio > self.THRESHOLDS["amount_zscore"]:
            return min(1.0, (ratio - 1) / 10)
        return 0.0

    async def _new_endpoint_check(self, tx_data: dict) -> float:
        sender = tx_data["sender"]
        endpoint = tx_data["endpoint"]

        async with async_session() as session:
            result = await session.execute(
                select(func.count(Transaction.id)).where(
                    Transaction.sender == sender,
                    Transaction.status.in_(COUNTED_STATUSES),
                    Transaction.endpoint == endpoint,
                )
            )
            count = int(result.scalar())

        if count == 0:
            return self.THRESHOLDS["new_endpoint_penalty"]
        return 0.0

    def _off_hours_check(self, tx_data: dict) -> float:
        ts = tx_data.get("timestamp")
        if isinstance(ts, datetime) and ts.tzinfo is not None:
            ts = ts.astimezone(timezone.utc)
        hour = ts.hour if isinstance(ts, datetime) else 12
        if hour >= 22 or hour < 6:
            return self.THRESHOLDS["off_hours_penalty"]
        return 0.0

    async def _loop_detection(self, tx_data: dict) -> float:
        sender = tx_data["sender"]
        endpoint = tx_data["endpoint"]
        now = datetime.now(timezone.utc)

        async with async_session() as session:
            result = await session.execute(
                select(func.count(Transaction.id)).where(
                    Transaction.sender == sender,
                    Transaction.status.in_(COUNTED_STATUSES),
                    Transaction.endpoint == endpoint,
                    Transaction.timestamp >= now - timedelta(minutes=2),
                )
            )
            count = int(result.scalar())

        if count > 20:
            return min(1.0, count / 50)
        return 0.0
