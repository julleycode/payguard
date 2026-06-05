"""ML-based anomaly scoring using Isolation Forest + StandardScaler pipeline."""

from pathlib import Path

import joblib
import numpy as np

from engine.features import FEATURE_NAMES

MODEL_PATH = Path(__file__).parent.parent / "models" / "anomaly_detector.joblib"


class MLAnomalyScorer:
    def __init__(self):
        self.model = None
        self.scaler = None
        self.loaded = False
        self._load_model()

    def _load_model(self):
        if MODEL_PATH.exists():
            pipeline = joblib.load(MODEL_PATH)
            self.model = pipeline["model"]
            self.scaler = pipeline["scaler"]
            self.loaded = True

    def score(self, features: dict) -> float:
        """Return anomaly score 0-1. Returns -1 if no model loaded."""
        if not self.loaded:
            return -1.0

        X = np.array([[features.get(f, 0) for f in FEATURE_NAMES]])
        X_scaled = self.scaler.transform(X)
        raw = self.model.decision_function(X_scaled)[0]
        # Isolation Forest: negative = anomalous. Typical range ~[-0.5, 0.5]
        normalized = max(0.0, min(1.0, 0.5 - raw))
        return round(float(normalized), 3)

    def is_anomaly(self, features: dict) -> bool:
        if not self.loaded:
            return False
        X = np.array([[features.get(f, 0) for f in FEATURE_NAMES]])
        X_scaled = self.scaler.transform(X)
        return int(self.model.predict(X_scaled)[0]) == -1
