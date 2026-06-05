"""
Train Isolation Forest anomaly detector on synthetic transaction data.
Phase 1: Generate normal baseline, train on clean data.
Phase 2: Generate attacks, validate detection rate.
"""

import asyncio
import os
import sys

# Set training DB BEFORE any project imports
_train_db = os.path.join(os.path.dirname(__file__), "..", "payguard_train.db")
if os.path.exists(_train_db):
    os.remove(_train_db)
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_train_db}"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import joblib
import numpy as np
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler

from db.database import async_session, init_db
from db.models import Transaction
from engine.features import FEATURE_NAMES, FeatureExtractor
from simulator.tx_generator import AGENTS, generate_normal_history, run_attack, seed_agents


async def extract_features(only_normal: bool = False) -> list[dict]:
    from sqlalchemy import select

    extractor = FeatureExtractor()
    out = []

    async with async_session() as session:
        query = select(Transaction).order_by(Transaction.timestamp)
        if only_normal:
            query = query.where(Transaction.flagged == 0)
        result = await session.execute(query)
        txs = result.scalars().all()

    total = len(txs)
    print(f"  Processing {total} transactions...")

    for i, tx in enumerate(txs):
        tx_data = {
            "sender": tx.sender,
            "receiver": tx.receiver,
            "amount_usd": tx.amount_usd,
            "endpoint": tx.endpoint,
            "method": tx.method,
            "timestamp": tx.timestamp,
        }
        features = await extractor.extract(tx_data)
        features["_label"] = "anomaly" if tx.flagged else "normal"
        out.append(features)

        if (i + 1) % 200 == 0:
            print(f"    {i + 1}/{total}")

    return out


async def main():
    from pathlib import Path

    print("=" * 60)
    print("  PayGuard ML Model Training")
    print("=" * 60)

    await init_db()
    await seed_agents()

    # Phase 1: Normal data only
    print("\n[1/6] Generating normal history (14 days × 80 tx/day)...")
    await generate_normal_history(days=14, tx_per_day=80)

    print("\n[2/6] Extracting normal features...")
    normal_feats = await extract_features(only_normal=True)
    print(f"  {len(normal_feats)} normal vectors")

    X_train = np.array([[f.get(n, 0) for n in FEATURE_NAMES] for f in normal_feats])

    scaler = StandardScaler()
    X_scaled = scaler.fit_transform(X_train)

    print("\n[3/6] Training Isolation Forest (200 trees)...")
    model = IsolationForest(
        n_estimators=200,
        contamination=0.05,
        max_samples="auto",
        random_state=42,
        n_jobs=-1,
    )
    model.fit(X_scaled)

    preds = model.predict(X_scaled)
    normal_ok = int((preds == 1).sum())
    print(f"  Normal accuracy: {normal_ok}/{len(X_train)} ({100 * normal_ok / len(X_train):.1f}%)")

    # Phase 2: Attack data
    print("\n[4/6] Generating attacks for validation...")
    for atk in ["velocity_spike", "amount_manipulation", "loop", "slow_drain"]:
        await run_attack(atk, agent_idx=0)

    print("\n[5/6] Validating detection...")
    all_feats = await extract_features(only_normal=False)
    attack_feats = [f for f in all_feats if f["_label"] == "anomaly"]

    if attack_feats:
        X_atk = np.array([[f.get(n, 0) for n in FEATURE_NAMES] for f in attack_feats])
        X_atk_s = scaler.transform(X_atk)
        preds_atk = model.predict(X_atk_s)
        scores_atk = model.decision_function(X_atk_s)
        detected = int((preds_atk == -1).sum())
        print(f"  Attacks detected: {detected}/{len(attack_feats)} "
              f"({100 * detected / len(attack_feats):.1f}%)")
        print(f"  Attack scores: mean={scores_atk.mean():.3f} range=[{scores_atk.min():.3f}, {scores_atk.max():.3f}]")

    scores_norm = model.decision_function(X_scaled)
    print(f"  Normal scores: mean={scores_norm.mean():.3f} range=[{scores_norm.min():.3f}, {scores_norm.max():.3f}]")

    # Save
    print("\n[6/6] Saving model...")
    model_dir = Path(__file__).parent.parent / "models"
    model_dir.mkdir(exist_ok=True)
    model_path = model_dir / "anomaly_detector.joblib"
    joblib.dump({"model": model, "scaler": scaler, "feature_names": FEATURE_NAMES}, model_path)
    print(f"  Saved: {model_path} ({model_path.stat().st_size / 1024:.1f} KB)")

    # Cleanup
    if os.path.exists(_train_db):
        os.remove(_train_db)

    print("\n" + "=" * 60)
    print("  Training complete. ML scoring active in demo_live.py")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
