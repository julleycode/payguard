import os

from dotenv import load_dotenv
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .models import Base

# Must run before the URL is read: this module is imported before main() runs.
load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./payguard.db")

# Hosting providers hand out postgres:// URLs; SQLAlchemy needs the async driver named
for _prefix in ("postgres://", "postgresql://"):
    if DATABASE_URL.startswith(_prefix):
        DATABASE_URL = "postgresql+asyncpg://" + DATABASE_URL.removeprefix(_prefix)

IS_POSTGRES = DATABASE_URL.startswith("postgresql")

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

engine = create_async_engine(DATABASE_URL, echo=False, pool_pre_ping=True, **_pool)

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
