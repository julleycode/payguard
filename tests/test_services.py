"""Market data, rate limit, and running several processes."""

import asyncio

import httpx
import pytest
from conftest import client_for
from sqlalchemy import text

import main
from api import rate_limit
from db.database import DB_MAX_CONNECTIONS, IS_POSTGRES, async_session, engine
from db.locks import lock_engine, sender_lock, single_server
from services.market import MarketDataError, market


async def test_prices_and_report_are_computed_from_the_source():
    prices = await market.prices()
    assert (prices["btc_usd"], prices["eth_usd"], prices["sol_usd"]) == (102000, 3980, 200)
    report = await market.report()
    assert report["assets"]["btc"]["change_24h_pct"] == 2.0
    assert report["assets"]["eth"]["change_24h_pct"] == -0.5
    assert report["assets"]["btc"]["range_24h_pct"] == 5.05
    assert report["risk_level"] == "medium"


@pytest.mark.parametrize(
    "index,overall", [(0, "bearish"), (44, "bearish"), (45, "neutral"), (56, "bullish")]
)
async def test_sentiment_levels(market_replies, index, overall):
    entry = {"value": str(index), "value_classification": "x", "timestamp": "1766534400"}
    market_replies["fng"] = (200, {"data": [entry]})
    assert (await market.sentiment())["overall"] == overall


@pytest.mark.parametrize(
    "reply",
    [
        (500, {}),
        (429, {}),
        (200, "<html>maintenance</html>"),
        (200, {}),
        (200, []),
        (200, {"open": "0", "high": "1", "low": "1", "last": "1"}),
        (200, {"open": "1", "high": "NaN", "low": "1", "last": "1"}),
        (200, {"open": "1", "high": "1", "low": "-1", "last": "1"}),
        (200, {"open": None, "high": "1", "low": "1", "last": "1"}),
    ],
)
async def test_bad_price_source_is_an_error_not_a_made_up_number(market_replies, reply):
    market_replies["ETH-USD"] = reply
    for call in (market.prices, market.report):
        with pytest.raises(MarketDataError):
            await call()


@pytest.mark.parametrize("body", [{"data": []}, {"data": None}, {"data": [{"value": "101"}]}])
async def test_bad_sentiment_source(market_replies, body):
    market_replies["fng"] = (200, body)
    with pytest.raises(MarketDataError):
        await market.sentiment()


async def test_source_is_called_once_for_parallel_requests(market_replies):
    await asyncio.gather(*[market.prices() for _ in range(50)])
    assert market_replies["calls"] == 3  # one per asset


# --- Rate limit ---


@pytest.fixture
def limited(monkeypatch):
    monkeypatch.setattr(main, "RATE_LIMIT_PER_MINUTE", 5)
    monkeypatch.setattr(rate_limit, "WINDOW", 10**12)  # never rolls over mid-test
    return main.create_app()


def from_ip(app, ip, **kwargs):
    transport = httpx.ASGITransport(app=app, client=(ip, 1))
    return httpx.AsyncClient(transport=transport, base_url="http://test", **kwargs)


async def test_rate_limit_is_per_client(limited):
    async with from_ip(limited, "10.0.0.1") as a, from_ip(limited, "10.0.0.2") as b:
        codes = [(await a.get("/")).status_code for _ in range(7)]
        assert codes == [200] * 5 + [429] * 2
        assert int((await a.get("/")).headers["Retry-After"]) > 0
        assert (await b.get("/")).status_code == 200


async def test_rate_limit_covers_key_guessing_but_not_the_key_holder(limited):
    async with from_ip(limited, "10.0.0.1") as c:
        guesses = [
            (await c.get("/dashboard/stats", headers={"X-API-Key": f"guess{i}"})).status_code
            for i in range(7)
        ]
        assert guesses == [401] * 5 + [429] * 2
        for _ in range(10):
            r = await c.get("/dashboard/stats", headers={"X-API-Key": "test-key"})
            assert r.status_code == 200
            assert (await c.get("/health")).status_code == 200


async def test_rate_limit_ignores_forwarded_header(limited):
    async with from_ip(limited, "10.0.0.1") as c:
        codes = [
            (await c.get("/", headers={"X-Forwarded-For": f"1.1.1.{i}"})).status_code
            for i in range(6)
        ]
    assert codes[-1] == 429


async def test_rate_limit_memory_is_bounded(limited, monkeypatch):
    monkeypatch.setattr(rate_limit, "MAX_CLIENTS", 3)
    codes = []
    for i in range(12):
        async with from_ip(limited, f"10.0.1.{i}") as c:
            codes.append((await c.get("/")).status_code)
    assert codes == [200] * 8 + [429] * 4


async def test_rate_limit_can_be_turned_off(api):
    assert {(await api.get("/")).status_code for _ in range(30)} == {200}


# --- Processes ---


@pytest.mark.skipif(IS_POSTGRES, reason="SQLite only")
async def test_second_server_on_same_sqlite_file_refuses_to_start():
    async with single_server():
        with pytest.raises(RuntimeError, match="PostgreSQL"):
            async with single_server():
                pass
    async with single_server():  # released again
        pass


@pytest.mark.skipif(not IS_POSTGRES, reason="PostgreSQL only")
async def test_connections_stay_within_the_limit():
    """More agents than connections: they wait their turn, and none is refused."""
    peak = 0

    async def one_agent(i):
        nonlocal peak
        async with sender_lock(f"0x{i}"), async_session() as session:
            await session.execute(text("SELECT pg_sleep(0.01)"))
            peak = max(peak, engine.pool.checkedout() + lock_engine.pool.checkedout())

    await asyncio.gather(*[one_agent(i) for i in range(100)])
    assert 1 < peak < DB_MAX_CONNECTIONS


@pytest.mark.skipif(not IS_POSTGRES, reason="PostgreSQL only")
async def test_events_reach_other_processes_even_when_large():
    from api import events

    queue = asyncio.Queue()
    async with events.listening():
        await asyncio.sleep(0.5)
        events.subscribers.add(queue)
        try:
            for endpoint in ("GET /x", "x" * 9000):
                await events.publish(
                    {
                        "transaction": {"endpoint": endpoint, "sender": "0xA"},
                        "anomaly": {"score": 0.1},
                        "final_decision": "allow",
                    }
                )
                assert '"final_decision": "allow"' in await asyncio.wait_for(queue.get(), 5)
        finally:
            events.subscribers.discard(queue)


async def test_standalone_server_is_gated():
    from payment_gateway.server import create_x402_app

    async with client_for(create_x402_app()) as c:
        assert (await c.get("/api/market-data")).status_code == 402
        assert (await c.get("/health")).status_code == 200
