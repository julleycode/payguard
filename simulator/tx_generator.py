"""
Transaction simulator. Generates realistic + attack transaction streams
for demo and testing purposes.
"""

import asyncio
import random
from datetime import datetime, timedelta, timezone

from db.database import async_session, init_db
from db.models import AgentProfile, Transaction

AGENTS = [
    {"address": "0xAgent1DataFetcher000000000000000001", "name": "data-fetcher"},
    {"address": "0xAgent2Analyzer00000000000000000002", "name": "analyzer"},
    {"address": "0xAgent3Reporter00000000000000000003", "name": "reporter"},
]

ENDPOINTS = [
    ("GET /api/market-data", 0.01),
    ("GET /api/sentiment-analysis", 0.02),
    ("POST /api/generate-report", 0.05),
]


async def seed_agents():
    from sqlalchemy import select

    async with async_session() as session:
        for agent in AGENTS:
            result = await session.execute(
                select(AgentProfile).where(AgentProfile.address == agent["address"])
            )
            if not result.scalar_one_or_none():
                session.add(
                    AgentProfile(
                        address=agent["address"],
                        name=agent["name"],
                        daily_cap=100.0,
                        max_per_tx=5.0,
                    )
                )
        await session.commit()


async def generate_normal_history(days: int = 7, tx_per_day: int = 50):
    """Seed DB with normal baseline transactions."""
    now = datetime.now(timezone.utc)

    async with async_session() as session:
        for day_offset in range(days, 0, -1):
            day_start = now - timedelta(days=day_offset)

            for _ in range(tx_per_day):
                agent = random.choice(AGENTS)
                endpoint, base_price = random.choice(ENDPOINTS)
                # Normal: small price variance, business hours
                hour = random.randint(8, 20)
                minute = random.randint(0, 59)
                ts = day_start.replace(hour=hour, minute=minute, second=random.randint(0, 59))

                tx = Transaction(
                    timestamp=ts,
                    sender=agent["address"],
                    receiver="0xServerWallet0000000000000000000000",
                    amount_usd=round(base_price * random.uniform(0.9, 1.1), 4),
                    endpoint=endpoint,
                    method=endpoint.split(" ")[0],
                    status="settled",
                    network="eip155:84532",
                    policy_decision="allow",
                    anomaly_score=round(random.uniform(0, 0.2), 3),
                )
                session.add(tx)

        await session.commit()

    print(f"Seeded {days * tx_per_day} normal transactions over {days} days")


async def run_attack(attack_type: str, agent_idx: int = 0):
    """Simulate an attack pattern."""
    agent = AGENTS[agent_idx]
    now = datetime.now(timezone.utc)
    txs = []

    if attack_type == "velocity_spike":
        # 100 transactions in 5 minutes (vs normal ~2/hour)
        for i in range(100):
            ts = now + timedelta(seconds=i * 3)
            txs.append(_make_tx(agent, "GET /api/market-data", 0.01, ts))

    elif attack_type == "amount_manipulation":
        # Same endpoint, price jumped 50x
        for i in range(10):
            ts = now + timedelta(seconds=i * 30)
            txs.append(_make_tx(agent, "GET /api/market-data", 0.50, ts))

    elif attack_type == "new_endpoint":
        # Agent suddenly calling unknown API
        for i in range(20):
            ts = now + timedelta(seconds=i * 15)
            txs.append(_make_tx(agent, "POST /api/evil-exfiltrate", 0.01, ts))

    elif attack_type == "loop":
        # Same request 200x in 1 minute
        for i in range(200):
            ts = now + timedelta(milliseconds=i * 300)
            txs.append(_make_tx(agent, "GET /api/market-data", 0.01, ts))

    elif attack_type == "slow_drain":
        # Slightly elevated spend over 6 hours, hard to detect per-tx
        for i in range(180):  # 30/hour for 6 hours (vs normal ~2/hour)
            ts = now + timedelta(minutes=i * 2)
            txs.append(_make_tx(agent, "GET /api/sentiment-analysis", 0.025, ts))

    async with async_session() as session:
        for tx in txs:
            session.add(tx)
        await session.commit()

    print(f"Attack '{attack_type}' simulated: {len(txs)} transactions from {agent['name']}")
    return txs


def _make_tx(agent: dict, endpoint: str, amount: float, ts: datetime, flagged: int = 1) -> Transaction:
    return Transaction(
        timestamp=ts,
        sender=agent["address"],
        receiver="0xServerWallet0000000000000000000000",
        amount_usd=amount,
        endpoint=endpoint,
        method=endpoint.split(" ")[0],
        status="settled",
        network="eip155:84532",
        flagged=flagged,
    )


async def main():
    await init_db()
    await seed_agents()
    await generate_normal_history(days=7, tx_per_day=50)
    print("\nRunning attack simulations...")
    await run_attack("velocity_spike", agent_idx=0)
    await run_attack("new_endpoint", agent_idx=1)
    print("Done. Database seeded with normal + attack data.")


if __name__ == "__main__":
    asyncio.run(main())
