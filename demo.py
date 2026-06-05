"""
Demo script — seeds data, runs attack simulations, evaluates through PayGuard.
Use this to demonstrate the full pipeline without real X402 payments.
"""

import asyncio
import sys
import os

sys.path.insert(0, os.path.dirname(__file__))

from db.database import init_db
from agents.orchestrator import PayGuardOrchestrator
from simulator.tx_generator import AGENTS, generate_normal_history, run_attack, seed_agents


async def main():
    print("=" * 60)
    print("  PayGuard Demo — Agent Payment Security")
    print("=" * 60)

    await init_db()
    await seed_agents()

    print("\n[1/4] Seeding 7 days of normal transaction history...")
    await generate_normal_history(days=7, tx_per_day=50)

    orchestrator = PayGuardOrchestrator()

    # --- Normal transaction ---
    print("\n[2/4] Evaluating normal transaction...")
    normal_tx = {
        "sender": AGENTS[0]["address"],
        "receiver": "0xServerWallet0000000000000000000000",
        "amount_usd": 0.01,
        "endpoint": "GET /api/market-data",
        "method": "GET",
        "timestamp": __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
    }
    result = await orchestrator.evaluate_transaction(normal_tx)
    print(f"  Decision: {result['final_decision']}")
    print(f"  Policy: {result['policy']['decision']}")
    print(f"  Anomaly: {result['anomaly']['score']}")

    # --- Attack: velocity spike ---
    print("\n[3/4] Simulating velocity spike attack...")
    await run_attack("velocity_spike", agent_idx=0)

    attack_tx = {
        "sender": AGENTS[0]["address"],
        "receiver": "0xServerWallet0000000000000000000000",
        "amount_usd": 0.01,
        "endpoint": "GET /api/market-data",
        "method": "GET",
        "timestamp": __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
    }
    result = await orchestrator.evaluate_transaction(attack_tx)
    print(f"  Decision: {result['final_decision']}")
    print(f"  Policy: {result['policy']['decision']}")
    print(f"  Policy reason: {result['policy']['reason']}")
    print(f"  Anomaly score: {result['anomaly']['score']}")
    print(f"  Anomaly flags: {result['anomaly']['flags']}")

    # --- Attack: unknown endpoint ---
    print("\n[4/4] Simulating unknown endpoint attack...")
    evil_tx = {
        "sender": AGENTS[1]["address"],
        "receiver": "0xServerWallet0000000000000000000000",
        "amount_usd": 0.01,
        "endpoint": "POST /api/evil-exfiltrate",
        "method": "POST",
        "timestamp": __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
    }
    result = await orchestrator.evaluate_transaction(evil_tx)
    print(f"  Decision: {result['final_decision']}")
    print(f"  Policy: {result['policy']['decision']}")
    print(f"  Policy reason: {result['policy']['reason']}")
    print(f"  Anomaly score: {result['anomaly']['score']}")
    print(f"  Anomaly flags: {result['anomaly']['flags']}")

    print("\n" + "=" * 60)
    print("  Demo complete. Start server with: python main.py")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
