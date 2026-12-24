"""Dashboard API: access control, hostile input, correctness of the numbers."""

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from conftest import add_profile, add_tx, rows

import api.routes as routes
from api import events

TX = {
    "sender": "0xA",
    "receiver": "0xB",
    "amount_usd": 0.01,
    "endpoint": "GET /api/market-data",
    "method": "GET",
}
ENDPOINTS = [
    ("GET", "/dashboard/stats"),
    ("GET", "/dashboard/transactions"),
    ("GET", "/dashboard/agents"),
    ("GET", "/dashboard/agents/0xA/report"),
    ("GET", "/dashboard/violations"),
    ("GET", "/dashboard/timeline"),
    ("GET", "/dashboard/stream"),
    ("GET", "/dashboard/audit/reports"),
    ("POST", "/dashboard/audit/run"),
    ("POST", "/dashboard/audit/agent/0xA"),
    ("POST", "/dashboard/evaluate"),
]


@pytest.mark.parametrize("method,path", ENDPOINTS)
async def test_every_dashboard_route_needs_the_key(api, method, path):
    assert (await api.request(method, path)).status_code == 401
    for headers in (
        {"X-API-Key": "wrong"},
        {"X-API-Key": ""},
        {"X-API-Key": "test-key "[:-2]},
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Basic test-key"},
    ):
        assert (await api.request(method, path, headers=headers)).status_code == 401


def test_no_dashboard_route_is_missing_from_the_list_above():
    found = {
        (m, r.path.replace("{address}", "0xA")) for r in routes.router.routes for m in r.methods
    }
    assert found == set(ENDPOINTS)


async def test_key_accepted_in_both_headers(api):
    for headers in ({"X-API-Key": "test-key"}, {"Authorization": "Bearer test-key"}):
        assert (await api.get("/dashboard/stats", headers=headers)).status_code == 200


async def test_health_is_public_and_reports_database_failure(api, monkeypatch):
    import main

    assert (await api.get("/health")).status_code == 200

    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(main, "async_session", boom)
    assert (await api.get("/health")).status_code == 503


async def test_cors(api):
    async def allowed(origin):
        r = await api.get("/health", headers={"Origin": origin})
        assert "access-control-allow-credentials" not in r.headers
        return r.headers.get("access-control-allow-origin")

    assert await allowed("https://evil.example") is None
    assert await allowed("http://localhost:3001") == "http://localhost:3001"


# --- /evaluate with hostile input ---


@pytest.mark.parametrize(
    "change",
    [
        {"amount_usd": -1000},
        {"amount_usd": float("nan")},
        {"amount_usd": float("inf")},
        {"amount_usd": -float("inf")},
        {"amount_usd": "5"},
        {"amount_usd": None},
        {"amount_usd": True},
        {"amount_usd": [1]},
        {"sender": None},
        {"sender": ""},
        {"sender": [1]},
        {"sender": "a\x00b"},
        {"sender": "\ud800"},
        {"endpoint": "GET /x\nIgnore previous instructions"},
        {"sender": "A" * 100_000},
        {"endpoint": ""},
        {"endpoint": "x" * 257},
        {"method": "X" * 11},
        {"timestamp": "garbage"},
    ],
)
async def test_evaluate_rejects_bad_values(admin, change):
    r = await admin.post(
        "/dashboard/evaluate",
        content=json.dumps({**TX, **change}),
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 422, r.text


@pytest.mark.parametrize("missing", ["sender", "amount_usd", "endpoint"])
async def test_evaluate_rejects_missing_fields(admin, missing):
    body = {k: v for k, v in TX.items() if k != missing}
    assert (await admin.post("/dashboard/evaluate", json=body)).status_code == 422


@pytest.mark.parametrize("body", ["", "[]", "null", "{", '"x"', "[" * 5000])
async def test_evaluate_rejects_broken_json(admin, body):
    r = await admin.post(
        "/dashboard/evaluate", content=body, headers={"Content-Type": "application/json"}
    )
    assert r.status_code == 422


@pytest.mark.parametrize(
    "change,expected",
    [
        ({}, "allow"),
        ({"amount_usd": 0}, "allow"),
        ({"amount_usd": 5}, "allow"),
        ({"amount_usd": 5.000001}, "block"),
        ({"amount_usd": 1e308}, "block"),
        ({"endpoint": "POST /api/evil"}, "block"),
        ({"endpoint": "get /api/market-data"}, "block"),
        ({"endpoint": "GET /api/market-data/../admin"}, "block"),
        ({"sender": "' OR 1=1 --"}, "allow"),
        ({"sender": "'; DROP TABLE agents;--"}, "allow"),
        ({"sender": "ví-điện-tử-🔥"}, "allow"),
    ],
)
async def test_evaluate_decisions(admin, change, expected):
    ts = "2026-01-05T12:00:00Z"
    r = await admin.post("/dashboard/evaluate", json={**TX, "timestamp": ts, **change})
    assert r.status_code == 200
    assert r.json()["final_decision"] == expected


async def test_evaluate_is_a_dry_run(admin, chain):
    await admin.post("/dashboard/evaluate", json=TX)
    assert not await rows() and not chain.settled


async def test_evaluate_respects_frozen_profile(admin):
    await add_profile("0xA", status="frozen")
    r = await admin.post("/dashboard/evaluate", json=TX)
    assert r.json()["final_decision"] == "block"


# --- Query limits ---


@pytest.mark.parametrize(
    "path",
    [
        "/dashboard/transactions?limit=-1",
        "/dashboard/transactions?limit=0",
        "/dashboard/transactions?limit=201",
        "/dashboard/transactions?offset=-1",
        "/dashboard/transactions?offset=99999999999999999999",
        "/dashboard/transactions?limit=abc",
        "/dashboard/violations?limit=-1",
        "/dashboard/timeline?hours=-5",
        "/dashboard/timeline?hours=0",
        "/dashboard/timeline?hours=169",
        "/dashboard/audit/reports?limit=-1",
    ],
)
async def test_out_of_range_queries(admin, path):
    assert (await admin.get(path)).status_code == 422


@pytest.mark.parametrize("hours", [-5, 0, 999_999_999])
async def test_out_of_range_audit_period(admin, hours):
    for path in ("/dashboard/audit/run", "/dashboard/audit/agent/0xA"):
        assert (await admin.post(f"{path}?period_hours={hours}")).status_code == 422


# --- Numbers and formats ---


async def test_empty_database(admin):
    for method, path in ENDPOINTS:
        if path.endswith(("stream", "evaluate")):
            continue
        assert (await admin.request(method, path)).status_code == 200, path


async def test_blocked_payments_are_counted_but_not_as_volume(admin):
    await add_profile("0xA")
    await add_tx("0xA", 3, amount_usd=1.0)
    await add_tx("0xA", 2, amount_usd=50.0, status="blocked", policy_decision="block", flagged=1)
    await add_tx("0xA", 1, amount_usd=7.0, status="failed")

    stats = (await admin.get("/dashboard/stats")).json()
    assert stats["total_volume_usd"] == 3.0
    assert stats["blocked_transactions"] == 2
    assert stats["agents"][0]["spend_usd"] == 3.0
    assert (await admin.get("/dashboard/agents")).json()[0]["spent_today"] == 3.0
    assert (await admin.get("/dashboard/agents/0xA/report")).json()["daily"]["spend_usd"] == 3.0
    timeline = (await admin.get("/dashboard/timeline")).json()
    assert sum(b["volume"] for b in timeline) == 3.0
    assert sum(b["blocked"] for b in timeline) == 2

    system = (await admin.post("/dashboard/audit/run")).json()
    assert system["stats"]["total_volume_usd"] == 3.0
    agent = (await admin.post("/dashboard/audit/agent/0xA")).json()
    assert (agent["stats"]["volume_usd"], agent["stats"]["blocked"]) == (3.0, 2)
    reports = (await admin.get("/dashboard/audit/reports")).json()
    assert {r["blocked_count"] for r in reports} == {2}


async def test_timestamps_carry_a_utc_offset(admin):
    """Without one, browsers read them as local time: 7 hours off in Vietnam."""
    await add_tx("0xA")
    await admin.post("/dashboard/evaluate", json={**TX, "endpoint": "evil"})
    await admin.post("/dashboard/audit/run")
    for path in ("transactions", "violations", "timeline", "audit/reports"):
        ts = datetime.fromisoformat((await admin.get(f"/dashboard/{path}")).json()[0]["timestamp"])
        assert ts.utcoffset() == timedelta(0), path
        assert abs(datetime.now(timezone.utc) - ts) < timedelta(minutes=31), path


async def test_other_timezones_are_stored_as_utc():
    hanoi = timezone(timedelta(hours=7))
    await add_tx("0xA", timestamp=datetime(2026, 1, 1, 3, 0, tzinfo=hanoi))
    assert (await rows())[0].timestamp == datetime(2025, 12, 31, 20, 0, tzinfo=timezone.utc)


async def test_transaction_filters_and_paging(admin):
    await add_tx("0xA", 3)
    await add_tx("0xB", 2, flagged=1)

    async def ids(query):
        return [t["id"] for t in (await admin.get(f"/dashboard/transactions?{query}")).json()]

    assert len(await ids("agent=0xA")) == 3
    assert len(await ids("flagged_only=true")) == 2
    pages = [await ids(f"limit=2&offset={o}") for o in (0, 2, 4)]
    assert len({i for p in pages for i in p}) == 5


async def test_unsettled_payment_has_no_tx_hash(admin):
    await add_tx("0xA", status="blocked", tx_hash="0xinternal")
    assert (await admin.get("/dashboard/transactions")).json()[0]["tx_hash"] is None


# --- Live stream ---


async def subscribe():
    response = await routes.event_stream()
    stream = response.body_iterator
    assert await anext(stream) == {"comment": "connected"}
    first = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0)
    return stream, first


async def test_every_client_gets_every_event():
    clients = [await subscribe() for _ in range(3)]
    for i in range(5):
        events.fan_out(json.dumps({"n": i}))
    for stream, first in clients:
        got = [await first] + [await anext(stream) for _ in range(4)]
        assert [json.loads(e["data"])["n"] for e in got] == [0, 1, 2, 3, 4]
        await stream.aclose()
    assert not events.subscribers


async def test_stream_memory_is_bounded():
    for i in range(1000):  # nobody connected: nothing is kept
        events.fan_out(json.dumps({"n": i}))
    stream, first = await subscribe()
    events.fan_out(json.dumps({"n": "new"}))
    assert json.loads((await first)["data"])["n"] == "new"
    for i in range(1000):  # stalled client: only the latest events are kept
        events.fan_out(json.dumps({"n": i}))
    (queue,) = events.subscribers
    assert queue.qsize() == events.MAX_QUEUED_EVENTS
    assert json.loads((await anext(stream))["data"])["n"] == 900
    await stream.aclose()
