import os
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from dotenv import load_dotenv
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .models import Base

# Must run before the URL is read: this module is imported before main() runs.
load_dotenv()

# Vercel pauses a server between requests and may start many of them. Nothing can run in the
# background there: a schedule calls /cron instead.
SERVERLESS = os.getenv("VERCEL") == "1"

DATABASE_URL = (
    os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or "sqlite+aiosqlite:///./payguard.db"
)

# Hosting providers hand out postgres:// URLs; SQLAlchemy needs the async driver named
for _prefix in ("postgres://", "postgresql://"):
    if DATABASE_URL.startswith(_prefix):
        DATABASE_URL = "postgresql+asyncpg://" + DATABASE_URL.removeprefix(_prefix)

IS_POSTGRES = DATABASE_URL.startswith("postgresql")

connect_args = {}
if IS_POSTGRES:
    # Providers add options for other drivers, which asyncpg refuses. Only sslmode matters.
    _url = urlsplit(DATABASE_URL)
    _options = dict(parse_qsl(_url.query))
    _ssl = _options.pop("sslmode", None) or _options.pop("ssl", None)
    for _name in ("channel_binding", "supa", "pgbouncer", "workaround", "connect_timeout"):
        _options.pop(_name, None)
    DATABASE_URL = urlunsplit(_url._replace(query=urlencode(_options)))
    if _ssl:
        connect_args["ssl"] = _ssl
    if SERVERLESS:
        # Many servers share the database through a pooler, which may give each transaction
        # another connection. Prepared statements must not be reused across them.
        connect_args |= {
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
            "prepared_statement_name_func": lambda: f"__payguard_{uuid4()}__",
        }

# Connections one server process may open on PostgreSQL: one for live events, the rest split
# between queries and per-agent locks. Beyond that, requests wait instead of failing.
DB_MAX_CONNECTIONS = int(os.getenv("DB_MAX_CONNECTIONS", "20"))
if DB_MAX_CONNECTIONS < 3:
    raise RuntimeError("DB_MAX_CONNECTIONS must be at least 3")
LOCK_POOL_SIZE = (DB_MAX_CONNECTIONS - 1) // 2
_pool = (
    {"pool_size": DB_MAX_CONNECTIONS - 1 - LOCK_POOL_SIZE, "max_overflow": 0}
    if IS_POSTGRES
    else {}
)

engine = create_async_engine(
    DATABASE_URL, echo=False, pool_pre_ping=True, connect_args=connect_args, **_pool
)

if engine.dialect.name == "sqlite":

    @event.listens_for(engine.sync_engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()


async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def init_db():
    async with engine.begin() as conn:
        if IS_POSTGRES:  # several processes may start at once
            await conn.execute(text("SELECT pg_advisory_xact_lock(402402)"))
        await conn.run_sync(Base.metadata.create_all)
        # create_all skips tables that exist, so add newer indexes to older databases here
        for index in Base.metadata.tables["transactions"].indexes:
            await conn.run_sync(index.create, checkfirst=True)


async def get_session() -> AsyncSession:
    async with async_session() as session:
        yield session
