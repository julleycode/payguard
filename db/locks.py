"""
Locks that keep spending caps exact.

Postgres: advisory locks, shared by every process on the database.
SQLite: in-process locks, so only one server process may use a database file.
"""

import asyncio
from contextlib import asynccontextmanager
from weakref import WeakValueDictionary

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from .database import DATABASE_URL, IS_POSTGRES, LOCK_POOL_SIZE, connect_args, engine

_local: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

# Its own pool: a payment holds its lock while it runs queries, so sharing one pool could
# leave every connection waiting for another.
lock_engine = (
    create_async_engine(
        DATABASE_URL,
        pool_size=LOCK_POOL_SIZE,
        max_overflow=0,
        pool_pre_ping=True,
        connect_args=connect_args,
    )
    if IS_POSTGRES
    else None
)


@asynccontextmanager
async def sender_lock(sender: str):
    """One payment at a time per agent, from evaluation until its row is stored."""
    async with _local.setdefault(sender, asyncio.Lock()):
        if lock_engine is None:
            yield
            return
        async with lock_engine.begin() as conn:
            await conn.execute(text("SET LOCAL lock_timeout = '30s'"))
            await conn.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:sender, 0))"),
                {"sender": sender},
            )
            yield


@asynccontextmanager
async def single_server():
    """Refuse to start a second server on the same SQLite file."""
    path = engine.url.database
    if IS_POSTGRES or not path or path == ":memory:":
        yield
        return
    try:
        import fcntl
    except ImportError:  # Windows
        yield
        return
    with open(f"{path}.lock", "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError(
                f"Another PayGuard server is using {path}. SQLite allows one process; "
                "use PostgreSQL to run several."
            ) from None
        yield
