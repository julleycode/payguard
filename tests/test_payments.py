"""Real X402 flow with real signatures. The question is always: did money move?"""

import asyncio
import base64
import json
import time

import httpx
import pytest
from conftest import Wallet, add_profile, add_tx, client_for, gather, rows
from sqlalchemy import select
from x402.http import HTTPFacilitatorClient

import main
from api.routes import orchestrator
from db.database import async_session
from db.models import AgentProfile
from payment_gateway.monitor import normalize_address
from services.market import market

pytestmark = pytest.mark.filterwarnings("ignore")


@pytest.mark.parametrize(
    "method,path,usdc_units",
    [
        ("GET", "/api/market-data", 1000),
        ("GET", "/api/sentiment-analysis", 2000),
        ("POST", "/api/generate-report", 5000),
    ],
)
async def test_paid_call_settles_and_is_recorded(api, chain, wallet, method, path, usdc_units):
    await add_profile(wallet.address)
    r = await wallet.pay(api, path, method)
    assert r.status_code == 200
    assert [s["value"] for s in chain.settled] == [usdc_units]
    (tx,) = await rows()
    assert tx.status == "settled"
    assert tx.tx_hash == chain.settled[0]["tx"]
    assert tx.amount_usd == usdc_units / 1e6
    assert tx.endpoint == f"{method} {path}"
    assert tx.policy_reason


async def test_no_payment_no_data(api, chain):
    for method, path in [("GET", "/api/market-data"), ("POST", "/api/generate-report")]:
        r = await api.request(method, path)
        assert r.status_code == 402
        assert "btc_usd" not in r.text
    assert not chain.settled and not await rows()


# --- PayGuard must stop money, not just write about it ---


@pytest.mark.parametrize("status", ["frozen", "suspended"])
async def test_inactive_agent_cannot_pay(api, chain, wallet, status):
    await add_profile(wallet.address, status=status)
    r = await wallet.pay(api)
    assert r.status_code == 402
    assert "btc_usd" not in r.text
    assert not chain.settled
    (tx,) = await rows()
    assert (tx.status, tx.policy_decision, tx.flagged) == ("blocked", "block", 1)
    assert status in tx.policy_reason


async def test_profile_address_case_does_not_matter(api, chain, wallet):
    await add_profile(wallet.address.lower(), status="frozen")
    assert (await wallet.pay(api)).status_code == 402
    assert not chain.settled


async def test_agent_max_per_tx(api, chain, wallet):
    await add_profile(wallet.address, max_per_tx=0.0015)
    assert (await wallet.pay(api)).status_code == 200
    assert (await wallet.pay(api, "/api/sentiment-analysis")).status_code == 402
    assert len(chain.settled) == 1


async def test_agent_daily_cap(api, chain, wallet):
    await add_profile(wallet.address, daily_cap=0.003)
    codes = [(await wallet.pay(api)).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 402, 402]
    assert len(chain.settled) == 3


async def test_default_daily_cap_applies_without_profile(api, chain, wallet):
    await add_tx(wallet.address, amount_usd=100.0)
    assert (await wallet.pay(api)).status_code == 402
    assert not chain.settled


async def test_parallel_payments_cannot_exceed_cap(api, chain, wallet):
    await add_profile(wallet.address, daily_cap=0.005)
    headers = [await wallet.sign(api) for _ in range(25)]
    rs = await asyncio.gather(*[api.get("/api/market-data", headers=h) for h in headers])
    assert sorted(r.status_code for r in rs) == [200] * 5 + [402] * 20
    assert len(chain.settled) == 5


async def test_runaway_loop_is_stopped(api, chain, wallet):
    """A normally quiet agent stuck in a loop gets cut off."""
    from datetime import datetime, timedelta, timezone

    await add_tx(
        wallet.address, 40, timestamp=datetime.now(timezone.utc) - timedelta(days=2)
    )
    codes = [(await wallet.pay(api)).status_code for _ in range(45)]
    assert codes[0] == 200
    assert codes[-1] == 402
    assert len(chain.settled) < 45


async def test_unhandled_route_variants_never_charge(api, chain, wallet):
    """These match the payment route but no handler, so charging would be for nothing."""
    for method, path in [
        ("GET", "/api/market-data/"),
        ("GET", "//api/market-data"),
        ("GET", "/API/market-data"),
        ("HEAD", "/api/market-data"),
    ]:
        headers = await wallet.sign(api)
        r = await api.request(method, path, headers=headers)
        assert "btc_usd" not in r.text, path
    assert not chain.settled


# --- Fail closed ---


async def test_evaluation_crash_denies_payment(api, chain, wallet, monkeypatch):
    async def boom(_):
        raise RuntimeError("db down")

    monkeypatch.setattr(orchestrator.policy_engine, "evaluate", boom)
    assert (await wallet.pay(api)).status_code == 402
    assert not chain.settled


async def test_broken_event_feed_does_not_affect_payment(api, chain, wallet, monkeypatch):
    async def boom(_):
        raise RuntimeError("sse down")

    monkeypatch.setattr(orchestrator, "_event_handlers", [boom])
    assert (await wallet.pay(api)).status_code == 200


# --- Forged, altered and reused payments ---


def tamper(headers, **auth):
    ((name, value),) = headers.items()
    data = json.loads(base64.b64decode(value))
    data["payload"]["authorization"].update(auth)
    return {name: base64.b64encode(json.dumps(data).encode()).decode()}


async def test_tampered_payment_rejected(api, chain, wallet):
    headers = await wallet.sign(api)
    for change in (
        {"value": "1"},
        {"to": Wallet().address},
        {"from": Wallet().address},
        {"validBefore": "1"},
        {"nonce": "0x" + "11" * 32},
    ):
        r = await api.get("/api/market-data", headers=tamper(headers, **change))
        assert r.status_code == 402, change
    assert not chain.settled and not await rows()


@pytest.mark.parametrize("value", ["garbage", "", "e30=", "bnVsbA==", "W10=", "A" * 20000])
async def test_malformed_payment_header(api, chain, value):
    r = await api.get("/api/market-data", headers={"PAYMENT-SIGNATURE": value})
    assert r.status_code in (400, 402)
    assert not chain.settled


async def test_cheap_payment_cannot_buy_expensive_endpoint(api, chain, wallet):
    headers = await wallet.sign(api, "/api/market-data")
    r = await api.post("/api/generate-report", headers=headers)
    assert r.status_code == 402
    assert not chain.settled


async def test_sequential_replay_rejected(api, chain, wallet):
    headers = await wallet.sign(api)
    codes = [(await api.get("/api/market-data", headers=headers)).status_code for _ in range(4)]
    assert codes == [200, 402, 402, 402]
    assert len(chain.settled) == 1


async def test_parallel_replay_rejected(api, chain, wallet):
    headers = await wallet.sign(api)
    rs = await asyncio.gather(
        *[api.get("/api/market-data", headers=headers) for _ in range(20)]
    )
    assert [r.status_code for r in rs].count(200) == 1
    assert len(chain.settled) == 1


async def test_address_case_cannot_reset_limits(api, chain, wallet):
    """The signature is valid for any spelling of the address."""
    await add_profile(wallet.address, daily_cap=0.001)
    for spelling in (wallet.address, wallet.address.lower(), "0x" + wallet.address[2:].upper()):
        headers = tamper(await wallet.sign(api), **{"from": spelling})
        await api.get("/api/market-data", headers=headers)
    assert len(chain.settled) == 1


# --- Settlement problems ---


async def test_unfunded_wallet_rejected_in_live_mode(api, chain, wallet):
    chain.broke.add(wallet.address.lower())
    assert (await wallet.pay(api)).status_code == 402
    assert not chain.settled


async def test_failed_settlement_returns_no_data_and_frees_budget(api, chain, wallet):
    await add_profile(wallet.address, daily_cap=0.001)
    chain.fail_settle = True
    r = await wallet.pay(api)
    assert r.status_code == 402 and "btc_usd" not in r.text
    assert (await rows())[0].status == "failed"
    chain.fail_settle = False
    assert (await wallet.pay(api)).status_code == 200


async def test_unknown_settlement_outcome_keeps_budget_reserved(chain, wallet, monkeypatch):
    """After a facilitator timeout the transfer may have happened, so it must still count."""
    async def timeout(*_a, **_k):
        raise httpx.ReadTimeout("facilitator timed out")

    monkeypatch.setattr(HTTPFacilitatorClient, "settle", timeout)
    await add_profile(wallet.address, daily_cap=0.001)
    async with client_for(main.create_app()) as api:
        r = await wallet.pay(api)
        assert r.status_code >= 400 and "btc_usd" not in r.text
        assert (await rows())[0].status == "pending"
        assert (await wallet.pay(api)).status_code == 402


async def test_broadcast_but_unconfirmed_payment_keeps_counting(chain, wallet, monkeypatch):
    """Found on a copy of Base Sepolia: the transfer went through after we gave up on it."""
    from x402 import SettleResponse

    async def slow_chain(*_a, **_k):
        return SettleResponse(
            success=False, error_reason="settlement_pending", transaction="0x" + "ab" * 32,
            network="eip155:84532",
        )

    monkeypatch.setattr(HTTPFacilitatorClient, "settle", slow_chain)
    await add_profile(wallet.address, daily_cap=0.001)
    async with client_for(main.create_app()) as api:
        assert (await wallet.pay(api)).status_code == 402
        assert (await rows())[0].status == "pending"
        assert (await wallet.pay(api)).status_code == 402
    assert [r.status for r in await rows()] == ["pending", "blocked"]


@pytest.mark.parametrize(
    "used,expired,status,spent",
    [
        (True, False, "settled", 0.001),
        (True, True, "settled", 0.001),
        (False, True, "failed", 0),
        (False, False, "pending", 0),
    ],
)
async def test_unknown_outcome_is_looked_up_on_chain(
    chain, wallet, monkeypatch, used, expired, status, spent
):
    from payment_gateway import reconcile

    async def broken(*_a, **_k):
        raise httpx.ReadTimeout("timeout")

    async def node(_url, calls):
        if calls[0][0] == "eth_getBlockByNumber":
            return [{"timestamp": hex(int(time.time()) + (10_000 if expired else 0))}]
        return ["0x" + f"{int(used):064x}" for _ in calls]

    monkeypatch.setattr(HTTPFacilitatorClient, "settle", broken)
    await add_profile(wallet.address)
    async with client_for(main.create_app()) as api:
        await wallet.pay(api)
    monkeypatch.setattr(reconcile.rpc, "batch", node)
    assert await reconcile.reconcile("node") == 0  # too recent, may still be settling

    monkeypatch.setattr(reconcile, "INTERVAL", 0)
    closed = await gather(*[reconcile.reconcile("node") for _ in range(5)])  # five processes
    assert sum(closed) == (0 if status == "pending" else 1)
    assert [r.status for r in await rows()] == [status]
    async with async_session() as session:
        profile = (await session.execute(select(AgentProfile))).scalar_one()
    assert profile.total_spent == pytest.approx(spent)


async def test_wrong_node_closes_nothing(chain, wallet, monkeypatch):
    from payment_gateway import reconcile

    async def broken(*_a, **_k):
        raise httpx.ReadTimeout("timeout")

    async def node(_url, calls):
        return [{"timestamp": hex(2**40)}] if calls[0][0] != "eth_call" else ["0x"]

    monkeypatch.setattr(HTTPFacilitatorClient, "settle", broken)
    monkeypatch.setattr(reconcile, "INTERVAL", 0)
    async with client_for(main.create_app()) as api:
        await wallet.pay(api)
    monkeypatch.setattr(reconcile.rpc, "batch", node)
    with pytest.raises(reconcile.rpc.RpcError):
        await reconcile.reconcile("node")
    assert (await rows())[0].status == "pending"


async def test_handler_crash_does_not_charge(chain, wallet, monkeypatch):
    async def boom(*_):
        raise RuntimeError("bug")

    monkeypatch.setattr(market, "prices", boom)
    async with client_for(main.create_app()) as api:
        assert (await wallet.pay(api)).status_code == 500
    assert not chain.settled
    assert (await rows())[0].status == "failed"


async def test_no_charge_when_market_source_is_down(api, chain, wallet, market_replies):
    market_replies["rpc"] = (500, "")
    r = await wallet.pay(api)
    assert r.status_code == 503 and "not charged" in r.text
    assert not chain.settled
    market_replies.clear()
    assert (await wallet.pay(api)).status_code == 200
    assert len(chain.settled) == 1


# --- Testnet mode: settlement is skipped ---


async def test_testnet_mode_replay_and_hashes(chain, wallet, monkeypatch):
    monkeypatch.setattr(main, "TESTNET_MODE", True)
    async with client_for(main.create_app()) as api:
        headers = await wallet.sign(api)
        assert (await api.get("/api/market-data", headers=headers)).status_code == 200
        assert (await api.get("/api/market-data", headers=headers)).status_code == 402
        assert (await wallet.pay(api)).status_code == 200
    assert not chain.settled
    assert len({t.tx_hash for t in await rows() if t.status == "settled"}) == 2


async def test_testnet_mode_accepts_unfunded_wallet_but_not_forgery(chain, wallet, monkeypatch):
    chain.broke.add(wallet.address.lower())
    victim = Wallet()
    chain.broke.add(victim.address.lower())
    monkeypatch.setattr(main, "TESTNET_MODE", True)
    async with client_for(main.create_app()) as api:
        assert (await wallet.pay(api)).status_code == 200
        forged = tamper(await wallet.sign(api), **{"from": victim.address})
        assert (await api.get("/api/market-data", headers=forged)).status_code == 402
    (tx,) = await rows()
    assert (tx.sender, tx.status) == (wallet.address, "settled")


async def test_agent_totals_under_load(api, chain):
    wallets = [Wallet() for _ in range(10)]
    for w in wallets:
        await add_profile(w.address)
    jobs = [(w, await w.sign(api)) for w in wallets for _ in range(8)]
    rs = await asyncio.gather(*[api.get("/api/market-data", headers=h) for _, h in jobs])
    assert {r.status_code for r in rs} == {200}
    assert len(chain.settled) == 80
    assert len({t.tx_hash for t in await rows()}) == 80
    async with client_for(main.create_app(), headers={"X-API-Key": "test-key"}) as admin:
        agents = (await admin.get("/dashboard/agents")).json()
    assert {a["total_transactions"] for a in agents} == {8}
    assert all(abs(a["total_spent"] - 0.008) < 1e-9 for a in agents)
    assert {normalize_address(a["address"]) for a in agents} == {w.address for w in wallets}
