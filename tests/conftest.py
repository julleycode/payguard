import asyncio
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# Set before any project import: the modules read these once, and a developer's own
# .env must never leak into a test run.
FACILITATOR_PORT = _free_port()
os.environ.update(
    # Set TEST_DATABASE_URL to run on PostgreSQL. Its tables are dropped!
    DATABASE_URL=os.getenv("TEST_DATABASE_URL")
    or f"sqlite+aiosqlite:///{tempfile.mkdtemp()}/test.db",
    FACILITATOR_URL=f"http://127.0.0.1:{FACILITATOR_PORT}",
    SERVER_EVM_ADDRESS="0x000000000000000000000000000000000000dEaD",
    NETWORK="eip155:84532",
    TESTNET_MODE="false",
    PAYGUARD_API_KEY="test-key",
    LLM_API_URL="",
    LLM_API_KEY="",
    RATE_LIMIT_PER_MINUTE="0",
    CORS_ORIGINS="http://localhost:3001",
)

import httpx
import pytest
import uvicorn
from eth_account import Account
from fake_facilitator import app as facilitator_app
from fake_market import handler as market_handler
from sqlalchemy import select
from x402 import x402Client
from x402.http import x402HTTPClient
from x402.mechanisms.evm import EthAccountSigner
from x402.mechanisms.evm.exact.register import register_exact_evm_client

import main
import services.market as market_module
from api.routes import orchestrator
from db.database import async_session, engine
from db.locks import lock_engine
from db.models import AgentProfile, Base, Transaction
from services import rpc


@pytest.fixture(scope="session", autouse=True)
def _facilitator_server():
    server = uvicorn.Server(
        uvicorn.Config(facilitator_app, port=FACILITATOR_PORT, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    yield
    server.should_exit = True
    thread.join(5)


@pytest.fixture
def chain():
    """State of the fake chain. `chain.settled` lists transfers that moved money."""
    st = facilitator_app.state
    st.used_nonces.clear()
    st.settled.clear()
    st.broke.clear()
    st.fail_settle = False
    return st


@pytest.fixture(autouse=True)
async def _clean_db():
    await engine.dispose()  # connections belong to the previous test's event loop
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()
    if lock_engine:
        await lock_engine.dispose()


@pytest.fixture(autouse=True)
def _no_ml(monkeypatch):
    """Rules only by default, so results do not depend on a locally trained model."""
    monkeypatch.setattr(orchestrator.anomaly_detector.ml_scorer, "loaded", False)


@pytest.fixture(autouse=True)
def market_replies(monkeypatch):
    """Canned upstream replies. Tests change this dict to break a source."""
    replies = {}
    real = httpx.AsyncClient
    monkeypatch.setattr(market_module.market, "_cache", {})
    monkeypatch.setattr(market_module.market, "_locks", {})
    monkeypatch.setattr(market_module.market, "_history", {})
    monkeypatch.setattr(market_module, "HISTORY_PAUSE", 0)

    class Client(real):
        def __init__(self, **kwargs):
            transport = httpx.MockTransport(lambda request: market_handler(request, replies))
            super().__init__(transport=transport, **kwargs)

    fake_httpx = type("httpx", (), {"AsyncClient": Client, "HTTPError": httpx.HTTPError})
    monkeypatch.setattr(market_module, "httpx", fake_httpx)
    monkeypatch.setattr(rpc, "httpx", fake_httpx)
    monkeypatch.setattr(rpc, "RETRY_WAITS", (0, 0, 0))
    return replies


def client_for(app, **kwargs) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test", timeout=30, **kwargs)


@pytest.fixture
async def api(chain):
    """Unauthenticated client on a fresh app: what a stranger or a paying agent sees."""
    async with client_for(main.create_app()) as client:
        yield client


@pytest.fixture
async def admin(chain):
    async with client_for(main.create_app(), headers={"X-API-Key": "test-key"}) as client:
        yield client


class Wallet:
    def __init__(self):
        self.account = Account.create()
        self.address = self.account.address
        client = x402Client()
        register_exact_evm_client(client, EthAccountSigner(self.account))
        self.http = x402HTTPClient(client)

    async def sign(self, client, path="/api/market-data", method="GET") -> dict:
        """Get the 402 offer and return the signed payment headers."""
        offer = await client.request(method, path)
        assert offer.status_code == 402, offer.text
        headers, _ = await self.http.handle_402_response(
            dict(offer.headers), offer.content, str(offer.request.url)
        )
        return headers

    async def pay(self, client, path="/api/market-data", method="GET") -> httpx.Response:
        return await client.request(
            method, path, headers=await self.sign(client, path, method)
        )


@pytest.fixture
def wallet() -> Wallet:
    return Wallet()


async def rows() -> list[Transaction]:
    async with async_session() as session:
        return list((await session.execute(select(Transaction).order_by(Transaction.id))).scalars())


async def add_profile(address, **kwargs):
    async with async_session() as session:
        session.add(AgentProfile(address=address, name="agent", **kwargs))
        await session.commit()


async def add_tx(sender, n=1, **kwargs):
    from datetime import datetime, timezone

    values = {
        "timestamp": datetime.now(timezone.utc),
        "receiver": "0xR",
        "amount_usd": 0.001,
        "endpoint": "GET /api/market-data",
        "status": "settled",
        **kwargs,
    }
    async with async_session() as session:
        session.add_all([Transaction(sender=sender, **values) for _ in range(n)])
        await session.commit()


async def gather(*coros):
    return await asyncio.gather(*coros)
