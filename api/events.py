"""
Live events for the dashboard stream.

Every process fans out to its own clients. On Postgres, events travel through LISTEN/NOTIFY,
so a client sees payments handled by any process.
"""

import asyncio
import json
import logging
from contextlib import asynccontextmanager

from sqlalchemy import text

from db.database import DATABASE_URL, IS_POSTGRES, SERVERLESS, connect_args, engine

logger = logging.getLogger("payguard.events")

CHANNEL = "payguard_events"
MAX_QUEUED_EVENTS = 100

# One bounded queue per connected client, so every client sees every event
subscribers: set[asyncio.Queue] = set()


def fan_out(message: str) -> None:
    for queue in subscribers:
        if queue.full():
            queue.get_nowait()  # slow client: drop its oldest event
        queue.put_nowait(message)


async def publish(event: dict) -> None:
    if SERVERLESS:  # no stream there, the dashboard asks every few seconds
        return
    message = json.dumps(event, default=str)
    if not IS_POSTGRES:
        fan_out(message)
        return
    if len(message.encode()) > 7500:  # NOTIFY payloads are limited to 8000 bytes
        message = json.dumps(
            {
                "transaction": {k: str(v)[:300] for k, v in event["transaction"].items()},
                "anomaly": {"score": event["anomaly"]["score"]},
                "final_decision": event["final_decision"],
            }
        )
    async with engine.begin() as conn:
        await conn.execute(text("SELECT pg_notify(:c, :m)"), {"c": CHANNEL, "m": message})


async def _listen() -> None:
    import asyncpg

    dsn = DATABASE_URL.replace("+asyncpg", "", 1)
    while True:
        conn = None
        try:
            conn = await asyncpg.connect(dsn, ssl=connect_args.get("ssl"))
            closed = asyncio.Event()
            conn.add_termination_listener(lambda *_: closed.set())
            await conn.add_listener(CHANNEL, lambda _c, _pid, _ch, message: fan_out(message))
            await closed.wait()
            logger.warning("Event listener lost its connection, reconnecting")
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as e:
            logger.warning("Event listener cannot connect, retrying: %r", e)
        finally:
            if conn and not conn.is_closed():
                await conn.close()
        await asyncio.sleep(1)


@asynccontextmanager
async def listening():
    task = asyncio.create_task(_listen()) if IS_POSTGRES and not SERVERLESS else None
    try:
        yield
    finally:
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
