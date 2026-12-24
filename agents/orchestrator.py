"""
Orchestrator agent. Coordinates policy checks, ML anomaly detection,
and LLM risk analysis for every incoming X402 transaction.
"""

import logging
import math

from engine.detector import AnomalyDetector, AnomalyResult
from engine.rules import Decision, PolicyEngine, PolicyResult

logger = logging.getLogger("payguard")


class PayGuardOrchestrator:
    """Central coordinator — every transaction flows through here."""

    def __init__(self):
        self.policy_engine = PolicyEngine()
        self.anomaly_detector = AnomalyDetector()
        self._event_handlers: list = []

    def on_event(self, handler):
        self._event_handlers.append(handler)

    async def evaluate_transaction(
        self, tx_data: dict, policy: PolicyEngine | None = None, violations=()
    ) -> dict:
        amount = tx_data["amount_usd"]
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            raise ValueError("amount_usd must be a number")
        if not math.isfinite(amount) or amount < 0:
            raise ValueError("amount_usd must be finite and not negative")

        policy_result = await (policy or self.policy_engine).evaluate(tx_data, violations)
        anomaly_result = await self.anomaly_detector.score(tx_data)
        final_decision = self._resolve(policy_result, anomaly_result)

        evaluation = {
            "transaction": tx_data,
            "policy": {
                "decision": policy_result.decision.value,
                "violations": policy_result.violations,
                "reason": policy_result.reason,
            },
            "anomaly": {
                "score": anomaly_result.score,
                "flags": anomaly_result.flags,
                "recommendation": anomaly_result.recommendation,
                "ml_score": anomaly_result.ml_score,
                "features": anomaly_result.features,
            },
            "llm_analysis": anomaly_result.llm_analysis,
            "final_decision": final_decision,
        }

        for handler in self._event_handlers:
            try:
                await handler(evaluation)
            except Exception:
                # A broken dashboard feed must not change a payment decision
                logger.exception("Event handler failed")

        return evaluation

    def _resolve(self, policy: PolicyResult, anomaly: AnomalyResult) -> str:
        if policy.decision == Decision.BLOCK:
            return "block"
        if anomaly.recommendation == "freeze":
            return "block"
        if policy.decision == Decision.WARN or anomaly.recommendation == "review":
            return "review"
        return "allow"
