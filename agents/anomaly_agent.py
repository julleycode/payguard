"""
Anomaly Agent — wraps the detector with agent identity.
In Day 3, this will get ML model inference on MI300X.
"""

from engine.detector import AnomalyDetector, AnomalyResult


class AnomalyAgent:
    def __init__(self):
        self.detector = AnomalyDetector()
        self.name = "AnomalyAgent"

    async def score(self, tx_data: dict) -> AnomalyResult:
        return await self.detector.score(tx_data)
