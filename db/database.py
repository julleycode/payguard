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

engine = create_async_engine(DATABASE_URL, echo=False, pool_pre_ping=True)
IS_POSTGRES = engine.dialect.name == "postgresql"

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
