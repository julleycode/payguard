"""
Train the anomaly model on synthetic traffic and report how it does on agents it never saw.

Agents differ in how busy they are, when they work and what their endpoints cost. Training,
calibration and test agents are separate, and features only use what happened before each
payment, exactly as in production.
"""

import asyncio
import os
import random
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
_tmp = tempfile.TemporaryDirectory()
# Set training DB BEFORE any project imports
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_tmp.name}/train.db"
sys.path.insert(0, str(ROOT))

import joblib
import numpy as np
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler

from db.database import async_session, init_db
from db.models import Transaction
from engine.features import FEATURE_NAMES, FeatureExtractor, features_to_vector
from engine.ml_scorer import MODEL_PATH, MODEL_VERSION, calibrate, raw_scores, to_unit

rng = random.Random(42)
NOW = datetime(2026, 1, 15, 14, tzinfo=timezone.utc)
SAMPLES_PER_AGENT = 60


def normal_history(agent: str) -> list[Transaction]:
    """Ten days of one agent's traffic, with its own rate, hours and prices."""
    per_hour = 10 ** rng.uniform(-0.5, 1.3)  # 0.3 to 20 calls an hour
    all_day = rng.random() < 0.3
    prices = {f"GET /{agent}/{i}": 10 ** rng.uniform(-3, 0) for i in range(rng.randint(1, 4))}
    txs, t = [], NOW - timedelta(days=10)
    while True:
        t += timedelta(hours=rng.expovariate(per_hour))
        if t >= NOW:
            return txs
        if all_day or 7 <= t.hour < 21 or rng.random() < 0.02:
            endpoint = rng.choice(list(prices))
            # Real clients retry and batch now and then
            for i in range(rng.randint(2, 4) if rng.random() < 0.05 else 1):
                at = t + timedelta(seconds=2 * i)
                txs.append(make_tx(agent, endpoint, prices[endpoint] * rng.uniform(0.8, 1.2), at))


def make_tx(agent, endpoint, amount, at) -> Transaction:
    return Transaction(
        timestamp=at, sender=agent, receiver="r", amount_usd=amount, endpoint=endpoint,
        method="GET", status="settled",
    )


def attacks(agent: str, history: list[Transaction]) -> dict[str, list[Transaction]]:
    last = history[-1]

    def series(n, gap, factor=1.0, endpoint=None):
        return [
            make_tx(agent, endpoint or last.endpoint, last.amount_usd * factor, NOW + gap * i)
            for i in range(1, n + 1)
        ]

    return {
        "loop (200 calls, 1 per 0.3s)": series(200, timedelta(seconds=0.3)),
        "burst (100 calls, 1 per 3s)": series(100, timedelta(seconds=3)),
        "price x50": series(5, timedelta(minutes=5), 50),
        "price x5": series(5, timedelta(minutes=5), 5),
        "price x2": series(5, timedelta(minutes=5), 2),
        "slow drain (60 calls, 1 per min)": series(60, timedelta(minutes=1)),
    }


async def store(txs):
    async with async_session() as session:
        session.add_all(txs)
        await session.commit()


async def vectors(txs) -> np.ndarray:
    extract = FeatureExtractor().extract
    rows = []
    for tx in txs:
        rows.append(
            features_to_vector(
                await extract(
                    {
                        "sender": tx.sender,
                        "endpoint": tx.endpoint,
                        "amount_usd": tx.amount_usd,
                        "timestamp": tx.timestamp,
                    }
                )
            )
        )
    return np.array(rows)


async def normal_vectors(prefix: str, agents: int) -> tuple[np.ndarray, dict]:
    histories, X = {}, []
    for i in range(agents):
        name = f"{prefix}{i}"
        histories[name] = history = normal_history(name)
        await store(history)
        # Always include the first calls, or every new agent would look anomalous
        rest = history[5:]
        X.append(await vectors(history[:5] + rng.sample(rest, min(SAMPLES_PER_AGENT, len(rest)))))
    return np.vstack(X), histories


async def main():
    await init_db()
    print("[1/4] Generating traffic for 60 training, 30 calibration and 30 test agents...")
    X_train, _ = await normal_vectors("train", 60)
    X_cal, _ = await normal_vectors("cal", 30)
    X_test, test_histories = await normal_vectors("test", 30)

    print(f"[2/4] Training on {len(X_train)} normal payments...")
    scaler = StandardScaler().fit(X_train)
    model = IsolationForest(n_estimators=200, max_samples=512, random_state=42)
    model.fit(scaler.transform(X_train))
    calibration = calibrate(raw_scores(model, scaler, X_cal))

    def flagged(X):
        return to_unit(raw_scores(model, scaler, X), calibration) >= 0.5

    print("[3/4] Testing on unseen agents (synthetic traffic, ML layer alone)")
    normal_rate = flagged(X_test).mean()
    print(f"  False alarms on normal payments: {normal_rate:.1%} of {len(X_test)}")
    results: dict[str, list] = {}
    for agent, history in list(test_histories.items())[:12]:
        for name in attacks(agent, history):
            victim = f"{agent}-{len(results)}-{name[:9]}"[:42]
            copy = [make_tx(victim, t.endpoint, t.amount_usd, t.timestamp) for t in history[-400:]]
            attack = attacks(victim, copy)[name]
            await store(copy + attack)
            step = max(1, len(attack) // 20)
            results.setdefault(name, []).append(flagged(await vectors(attack[::step])))
    for name, runs in results.items():
        caught = sum(r.any() for r in runs)
        rate = np.concatenate(runs).mean()
        print(f"  {name:34} attacks noticed {caught}/{len(runs)}, payments flagged {rate:.0%}")

    print("[4/4] Saving model...")
    MODEL_PATH.parent.mkdir(exist_ok=True)
    joblib.dump(
        {
            "version": MODEL_VERSION,
            "model": model,
            "scaler": scaler,
            "calibration": calibration,
            "feature_names": FEATURE_NAMES,
        },
        MODEL_PATH,
    )
    print(f"  Saved: {MODEL_PATH} ({MODEL_PATH.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    asyncio.run(main())
