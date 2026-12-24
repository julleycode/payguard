"""Attacks and accidents found by review, human approval, receipts, and the MCP server."""

import asyncio
import base64
import copy
import hashlib
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import uvicorn
from conftest import add_profile, gather, rows
from eth_account import Account
from fake_node import MOODY_SWAP, NODE, ROUTER, THIEF, USDC_ADDR
from mcp import Client
from sqlalchemy import select, update
from test_wallet import (
    ADMIN,
    NETWORK,
    SHOP,
    ask,
    make,  # noqa: F401
    node,  # noqa: F401
    patch,
    scan,
    server,  # noqa: F401
    status_of,
)

import payguard_mcp
from db.database import async_session
from db.models import AgentWallet, Approval, DecisionReceipt, OpenTransaction, PolicyVersion
from engine.detector import AnomalyDetector
from payment_gateway import managed, receipts, reconcile
from services import rpc
from wallet import chain, watch
from wallet.chain import PERMIT2


def approve(units):
    return "0x095ea7b3" + ROUTER[2:].rjust(64, "0") + hex(units)[2:].rjust(64, "0")


# --- Review findings ---


async def test_swap_that_takes_more_when_mined_is_stopped_by_the_cap(node, make):
    agent = await make(daily_cap=6)
    for _ in range(4):
        await agent.call(USDC_ADDR, approve(5_000_000))
        await agent.call(ROUTER, MOODY_SWAP)
    assert node.balances[USDC_ADDR, THIEF] <= 5_000_000
    counted = sum(r.amount_usd for r in await rows() if r.status in ("settled", "pending"))
    assert counted >= node.balances[USDC_ADDR, THIEF] / 1e6


async def test_failed_send_is_withdrawn_all_at_once(node, make):
    agent = await make()

    node.reject = "insufficient funds"
    assert not (await agent.transfer()).is_success
    node.reject = None
    async with async_session() as session:
        assert (await session.get(AgentWallet, agent.address)).next_nonce == 0
        assert not list(await session.scalars(select(OpenTransaction)))
    assert (await agent.transfer()).status_code == 200


async def test_withdrawn_transaction_is_not_sent_by_the_background_loop(node, make, monkeypatch):
    agent = await make()
    async with async_session() as session:
        for i in range(2):  # the loop has read both, then the second is withdrawn
            session.add(
                OpenTransaction(tx_hash=f"0x{i:064x}", address=agent.address, nonce=i, raw="0x")
            )
        await session.commit()
    sent = []

    async def close(_url, tx):
        async with async_session() as session:
            for other in await session.scalars(select(OpenTransaction)):
                if other.tx_hash != tx.tx_hash:
                    await session.delete(other)
            await session.commit()

    async def broadcast(_url, tx):
        sent.append(tx.tx_hash)

    monkeypatch.setattr(chain, "close_if_final", close)
    monkeypatch.setattr(chain, "broadcast", broadcast)
    await watch.check_transactions(NODE)
    assert len(sent) == 1


async def test_permit2_is_refused(server, node, make):
    body = {"name": "x", "daily_cap": 1, "max_per_tx": 1, "contracts": {PERMIT2: "pay"}}
    assert (await server.post("/dashboard/wallets", json=body, headers=ADMIN)).status_code == 422
    agent = await make()
    async with async_session() as session:  # listed before the rule existed
        await session.execute(update(AgentWallet).values(contracts={PERMIT2: "pay"}))
        await session.commit()
    assert (await agent.call(PERMIT2, "0x87517c45" + "00" * 128)).status_code == 403


async def test_two_payments_in_one_transaction_both_count(server, node):
    sender = Account.create().address
    await add_profile(sender, daily_cap=20)
    report = {"success": True, "tx_hash": "0x" + "ee" * 32}
    for usd in (4, 5):
        approval = await ask(server, sender, usd)
        url = f"/dashboard/authorize/{approval['id']}/complete"
        assert (await server.post(url, json=report, headers=ADMIN)).status_code == 200
    assert sum(r.amount_usd for r in await rows() if r.status == "settled") == 9


async def test_payment_reported_without_hash_is_counted_once(server, node):
    sender = Account.create().address
    await add_profile(sender, daily_cap=20)
    await scan(node)
    approval = await ask(server, sender, 4)
    url = f"/dashboard/authorize/{approval['id']}/complete"
    await server.post(url, json={"success": True}, headers=ADMIN)
    node.transfer_outside(sender, (SHOP, 4))
    assert await scan(node) == 0
    # The same amount again was not approved
    node.transfer_outside(sender, (SHOP, 4), tx_hash="0x" + "dd" * 32)
    assert await scan(node) == 1


async def test_failing_report_does_not_look_like_a_failed_payment(monkeypatch):
    paid = []

    def handler(request):
        if request.url.path.endswith("/complete"):
            raise httpx.ConnectError("restarting")
        return httpx.Response(200, json={"approved": True, "id": "ext-1", "reason": None})

    client = httpx.AsyncClient

    def fake(**kwargs):
        return client(**kwargs, transport=httpx.MockTransport(handler))

    async def no_wait(_):
        pass

    monkeypatch.setattr(managed.httpx, "AsyncClient", fake)
    monkeypatch.setattr(managed.asyncio, "sleep", no_wait)
    async with managed.authorized("http://p", "k", SHOP, SHOP, 1, "job"):
        paid.append(1)
    assert paid == [1]


async def test_payment_mined_under_another_hash_is_recognised(node, make):
    agent = await make()
    assert (await agent.sign(units=1000)).status_code == 200
    [row] = await rows()
    pid = row.tx_hash
    await reconcile.close_payment(pid, "settled", "0x" + "aa" * 32)  # what the facilitator said
    assert not await watch._book(NETWORK, agent.address, SHOP, 1000, "0x" + "bb" * 32, [pid])
    assert len(await rows()) == 1


async def test_failed_own_api_call_keeps_the_signed_amount_reserved(node, make):
    agent = await make()
    await agent.sign(units=1000)

    class Payload:
        payload = {"authorization": {"from": agent.address, "nonce": "0x" + "ab" * 32}}

    class Context:
        payment_payload = Payload
        reason = "handler_failed"

    from main import NETWORK as network
    from payment_gateway.guard import PaymentGuard

    await PaymentGuard(None, network).on_canceled(Context)
    assert [r.status for r in await rows()] == ["pending"]


async def test_eth_to_a_swap_contract_must_return_something(node, make):
    agent = await make()
    r = await agent.call(ROUTER, eth=0.0001)
    assert r.status_code == 403 and "bad_swap" in r.text


async def test_node_errors_do_not_leak_the_api_key(monkeypatch):
    real = httpx.AsyncClient

    def fake(**kwargs):
        reply = httpx.MockTransport(lambda _: httpx.Response(403))
        return real(**{**kwargs, "transport": reply})

    monkeypatch.setattr(rpc.httpx, "AsyncClient", fake)
    with pytest.raises(rpc.RpcError) as e:
        await rpc.batch("https://node.example/v2/SECRETKEY", [("eth_blockNumber", [])])
    assert "SECRETKEY" not in str(e.value) and "403" in str(e.value)


# --- Human approval ---


async def waiting(server):
    return (await server.get("/dashboard/approvals", headers=ADMIN)).json()


async def answer(server, approval_id, approve=True):
    url = f"/dashboard/approvals/{approval_id}"
    return await server.post(url, json={"approve": approve}, headers=ADMIN)


async def test_large_payment_waits_for_a_person(server, node, make):
    agent = await make(approve_above=2)
    assert (await agent.transfer(usdc="1")).status_code == 200
    r = await agent.transfer(usdc="3")
    assert (r.status_code, r.json()["error"]) == (403, "approval_required")
    again = await agent.transfer(usdc="3")
    assert again.json()["approval_id"] == r.json()["approval_id"]  # asks only once
    assert node.balances[USDC_ADDR, SHOP] == 1_000_000

    [item] = await waiting(server)
    assert item["receiver"].lower() == SHOP and item["amount_usd"] == pytest.approx(3, abs=0.1)
    assert (await answer(server, item["id"])).status_code == 200
    assert (await answer(server, item["id"], False)).status_code == 404
    # The yes is for this payment, once
    assert (await agent.transfer(usdc="3.1")).json()["error"] == "approval_required"
    assert (await agent.transfer(usdc="3")).status_code == 200
    assert (await agent.transfer(usdc="3")).json()["error"] == "approval_required"
    assert node.balances[USDC_ADDR, SHOP] == 4_000_000


async def test_denied_and_expired_approvals_do_not_pay(server, node, make):
    agent = await make(approve_above=2)
    first = (await agent.transfer(usdc="3")).json()["approval_id"]
    await answer(server, first, approve=False)
    refused = await agent.transfer(usdc="3")  # a no is final: the person is not asked again
    assert refused.json()["error"] == "blocked" and not await waiting(server)
    second = (await agent.transfer(usdc="3.5")).json()["approval_id"]
    await answer(server, second)
    async with async_session() as session:
        old = datetime.now(timezone.utc) - timedelta(hours=2)
        await session.execute(update(Approval).values(created_at=old))
        await session.commit()
    assert (await agent.transfer(usdc="3.5")).json()["error"] == "approval_required"
    assert node.balances[USDC_ADDR, SHOP] == 0


async def test_approval_does_not_lift_other_limits(server, node, make):
    agent = await make(approve_above=2)
    assert (await agent.transfer(to=THIEF, usdc="3")).json()["error"] == "blocked"
    assert (await agent.transfer(usdc="6")).json()["error"] == "blocked"
    approval = (await agent.transfer(usdc="3")).json()["approval_id"]
    await answer(server, approval)
    await patch(server, agent, daily_cap=1)
    assert (await agent.transfer(usdc="3")).json()["error"] == "blocked"


async def test_unusual_large_payment_goes_to_the_person(server, node, make, monkeypatch):
    agent = await make(approve_above=2)
    real = AnomalyDetector.score

    async def freeze(self, tx):
        result = await real(self, tx)
        result.recommendation, result.flags = "freeze", ["amount_anomaly:1.00"]
        return result

    monkeypatch.setattr(AnomalyDetector, "score", freeze)
    assert (await agent.transfer(usdc="1")).json()["error"] != "approval_required"  # no person
    held = (await agent.transfer(usdc="3")).json()
    assert held["error"] == "approval_required"
    await answer(server, held["approval_id"])
    assert (await agent.transfer(usdc="3")).status_code == 200
    assert (await agent.transfer(THIEF, usdc="3")).json()["error"] != "approval_required"


async def test_parallel_use_of_one_approval_pays_once(server, node, make):
    agent = await make(approve_above=2)
    await answer(server, (await agent.sign(units=3_000_000)).json()["approval_id"])
    replies = await gather(
        *(agent.sign(units=3_000_000, nonce="0x" + f"{i:064x}") for i in range(4))
    )
    assert sorted(r.status_code for r in replies) == [200, 403, 403, 403]


async def test_agent_cannot_flood_or_answer_approvals(server, node, make):
    agent = await make(approve_above=1)
    replies = [await agent.transfer(usdc=f"2.{i}") for i in range(1, 8)]
    assert [r.status_code for r in replies].count(429) == 2
    item = (await waiting(server))[0]
    url = f"/dashboard/approvals/{item['id']}"
    r = await server.post(url, json={"approve": True}, headers=agent.headers)
    assert r.status_code == 401


async def test_threshold_can_be_switched_off(server, node, make):
    agent = await make(approve_above=1)
    await patch(server, agent, daily_cap=9)
    assert (await agent.transfer(usdc="2")).status_code == 403
    await patch(server, agent, approve_above=None)
    assert (await agent.transfer(usdc="2")).status_code == 200


# --- Emergency stop ---


async def test_emergency_stop(server, node, make):
    agent = await make()
    other = Account.create().address
    await add_profile(other)

    async def stop(on):
        r = await server.post("/dashboard/stop", json={"stopped": on}, headers=ADMIN)
        assert r.status_code == 200

    await stop(True)
    await stop(True)
    assert (await server.get("/dashboard/status", headers=ADMIN)).json()["stopped"]
    assert "emergency_stop" in (await agent.transfer()).text
    assert (await agent.sign()).status_code == 403
    assert not (await ask(server, other, 1))["approved"]
    r = await server.post("/dashboard/stop", json={"stopped": False}, headers=agent.headers)
    assert r.status_code == 401
    await stop(False)
    assert (await agent.transfer()).status_code == 200


# --- Receipts ---


async def exported(server, address):
    return (await server.get(f"/dashboard/receipts/{address}", headers=ADMIN)).json()


async def test_every_decision_has_a_receipt_with_its_policy(server, node, make):
    agent = await make(approve_above=4)
    await agent.transfer()
    await agent.transfer(to=THIEF)
    await patch(server, agent, daily_cap=20)
    await agent.transfer(usdc="4.5")
    data = await exported(server, agent.address)
    bodies = [json.loads(r["body"]) for r in data["receipts"]]
    assert [b["decision"] for b in bodies] == ["allow", "block", "hold"]
    assert bodies[0]["policy"] == bodies[1]["policy"] != bodies[2]["policy"]
    assert json.loads(data["policies"][bodies[2]["policy"]])["agent"]["daily_cap"] == 20
    result = receipts.verify(data, receipts.public_key())
    assert result["valid"] and result["receipts"] == 3


async def test_any_change_to_the_receipts_is_found(server, node, make):
    agent = await make()
    for _ in range(3):
        await agent.transfer()
    good = await exported(server, agent.address)

    def tampered(change):
        data = copy.deepcopy(good)
        change(data)
        return receipts.verify(data, receipts.public_key())["valid"]

    def edit(d):
        d["receipts"][1]["body"] = d["receipts"][1]["body"].replace(SHOP[2:], THIEF[2:])

    def edit_and_rehash(d):
        edit(d)
        r = d["receipts"][1]
        r["hash"] = hashlib.sha256(r["body"].encode()).hexdigest()

    def policy(d):
        key = next(iter(d["policies"]))
        d["policies"][key] = d["policies"][key].replace("10", "99")

    assert receipts.verify(good, receipts.public_key())["valid"]
    assert not tampered(edit)
    assert not tampered(edit_and_rehash)
    assert not tampered(policy)
    assert not tampered(lambda d: d["receipts"].pop(0))
    assert not tampered(lambda d: d["receipts"].pop(1))
    assert not tampered(lambda d: d["receipts"].reverse())
    assert not receipts.verify(good, "00" * 32)["valid"]


async def test_check_finds_a_change_in_the_database(server, node, make):
    agent = await make()
    await agent.transfer()
    url = f"/dashboard/receipts/{agent.address}/check"
    assert (await server.get(url, headers=ADMIN)).json()["valid"]
    async with async_session() as session:
        await session.execute(update(PolicyVersion).values(body="{}"))
        await session.commit()
    assert not (await server.get(url, headers=ADMIN)).json()["valid"]


async def test_parallel_decisions_keep_the_chain_whole(server, node, make):
    agent = await make()
    await gather(*(agent.sign(units=1000, nonce="0x" + f"{i:064x}") for i in range(8)))
    async with async_session() as session:
        assert len(list(await session.scalars(select(DecisionReceipt)))) == 8
    assert receipts.verify(await exported(server, agent.address))["valid"]


# --- MCP server ---


@pytest.fixture
async def live(server):
    """The app on a real port, because the client library also makes blocking requests."""
    config = uvicorn.Config(server._transport.app, port=0, lifespan="off", log_level="error")
    running = uvicorn.Server(config)
    task = asyncio.create_task(running.serve())
    while not running.started:
        await asyncio.sleep(0.01)
    yield f"http://127.0.0.1:{running.servers[0].sockets[0].getsockname()[1]}"
    running.should_exit = True
    await task


@pytest.fixture
def mcp_agent(live, node, make, monkeypatch):
    async def create(**settings):
        agent = await make(**settings)
        monkeypatch.setenv("PAYGUARD_URL", live)
        monkeypatch.setenv("PAYGUARD_WALLET_TOKEN", agent.token)
        monkeypatch.setattr(payguard_mcp, "_wallet", None)
        return agent

    return create


async def tool(name, **arguments):
    """Call it the way an MCP client does, outside the server's event loop."""

    async def call():
        async with Client(payguard_mcp.server) as client:
            result = await client.call_tool(name, arguments)
        return json.loads(result.content[0].text)

    return await asyncio.to_thread(asyncio.run, call())


async def test_mcp_tools(server, node, mcp_agent):
    agent = await mcp_agent(approve_above=3)
    info = await tool("wallet_info")
    assert info["address"] == agent.address and info["daily_cap"] == 10
    paid = await tool("send_usdc", to=SHOP, amount_usdc="1", request_id="a")
    assert paid["status"] in ("done", "settled", "pending")
    await tool("send_usdc", to=SHOP, amount_usdc="1", request_id="a")
    assert node.balances[USDC_ADDR, SHOP] == 1_000_000
    denied = await tool("send_usdc", to=THIEF, amount_usdc="1", request_id="b")
    assert denied["status"] == "denied" and "recipient" in denied["reason"]
    held = await tool("send_usdc", to=SHOP, amount_usdc="4", request_id="c")
    assert held["status"] == "needs_approval"
    await answer(server, (await waiting(server))[0]["id"])
    await tool("send_usdc", to=SHOP, amount_usdc="4", request_id="c")
    assert node.balances[USDC_ADDR, SHOP] == 5_000_000


async def test_mcp_does_not_call_plain_http(mcp_agent):
    await mcp_agent()
    assert (await tool("call_paid_api", url="http://169.254.169.254/"))["status"] == "denied"


async def test_mcp_token_never_appears_in_answers(mcp_agent):
    agent = await mcp_agent()
    bad = await tool("send_usdc", to="x", amount_usdc="1", request_id="q")
    for reply in (await tool("wallet_info"), bad):
        assert agent.token not in json.dumps(reply)


# --- A malicious API that asks for the whole balance ---


@pytest.mark.parametrize(("price", "paid"), [(1000, True), (2_000_000, True), (100_000_000, False)])
async def test_malicious_x402_api_cannot_drain_the_wallet(
    server, node, mcp_agent, monkeypatch, price, paid
):
    """The x402 flaw published in October 2026: the server names any price, the client signs."""
    agent = await mcp_agent()
    signatures = []

    def shop(request):
        if signature := request.headers.get("payment-signature"):
            signatures.append(json.loads(base64.b64decode(signature)))
            return httpx.Response(200, json={"weather": "sunny"})
        offer = {
            "x402Version": 2,
            "resource": {"url": str(request.url)},
            "accepts": [
                {
                    "scheme": "exact",
                    "network": NETWORK,
                    "asset": USDC_ADDR,
                    "amount": str(price),
                    "payTo": SHOP,
                    "maxTimeoutSeconds": 60,
                    "extra": {"name": "USDC", "version": "2"},
                }
            ],
        }
        header = base64.b64encode(json.dumps(offer).encode()).decode()
        return httpx.Response(402, headers={"payment-required": header}, json={})

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda *_, **__: httpx.MockTransport(shop))
    reply = await tool("call_paid_api", url="https://weather.example/")
    if paid:
        assert reply["data"] == {"weather": "sunny"}, reply
        assert len(signatures) == 1
    else:
        assert reply["status"] == "denied" and "max_per_transaction" in reply["reason"], reply
        assert not signatures
    assert await status_of(agent.address) == "active"
