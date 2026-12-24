"""ML anomaly scoring: Isolation Forest plus distance from normal behaviour.

An Isolation Forest barely tells "a bit unusual" from "500 times the usual price", since
both simply end up outside the training range. The distance term does grow with the size of
the jump. Both are calibrated on normal traffic the model was not trained on, with 0.5 at
the 99.5th percentile. scripts/train_model.py prints the resulting false alarm rate.
"""

import logging
from pathlib import Path

import joblib
import numpy as np

from engine.features import FEATURE_NAMES, features_to_vector

logger = logging.getLogger("payguard.ml")

MODEL_PATH = Path(__file__).parent.parent / "models" / "anomaly_detector.joblib"
MODEL_VERSION = 2
CALIBRATION_QUANTILE = 0.995


def raw_scores(model, scaler, X: np.ndarray) -> np.ndarray:
    """Two columns, both rising with oddness: forest score, largest deviation."""
    scaled = scaler.transform(X)
    return np.column_stack([-model.score_samples(scaled), np.abs(scaled).max(axis=1)])


def calibrate(normal_scores: np.ndarray) -> dict:
    return {
        "typical": np.median(normal_scores, axis=0).tolist(),
        "limit": np.quantile(normal_scores, CALIBRATION_QUANTILE, axis=0).tolist(),
    }


def to_unit(scores: np.ndarray, calibration: dict) -> np.ndarray:
    """0 = typical, 0.5 = calibration limit, 1 = at least twice as far out as the limit."""
    typical, limit = np.array(calibration["typical"]), np.array(calibration["limit"])
    return np.clip((scores - typical) / (limit - typical) * 0.5, 0, 1).max(axis=1)


class MLAnomalyScorer:
    def __init__(self):
        self.pipeline = None
        self.loaded = False
        self._load_model()

    def _load_model(self):
        if not MODEL_PATH.exists():
            logger.warning("No ML model at %s; run scripts/train_model.py", MODEL_PATH)
            return
        pipeline = joblib.load(MODEL_PATH)
        if (
            pipeline.get("version") != MODEL_VERSION
            or pipeline.get("feature_names") != FEATURE_NAMES
        ):
            logger.warning("ML model is outdated and not used; run scripts/train_model.py")
            return
        self.pipeline = pipeline
        self.loaded = True

    def score(self, features: dict) -> float:
        """Return anomaly score 0-1. Returns -1 if no model loaded."""
        if not self.loaded:
            return -1.0
        p = self.pipeline
        raw = raw_scores(p["model"], p["scaler"], np.array([features_to_vector(features)]))
        return round(float(to_unit(raw, p["calibration"])[0]), 3)

    def is_anomaly(self, features: dict) -> bool:
        return self.score(features) >= 0.5
