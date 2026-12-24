"""Managed wallets: what an agent, a thief with its token, or a hostile contract can do."""

import asyncio
import time

import httpx
import pytest
from conftest import add_profile, client_for, gather, rows
from cryptography.fernet import Fernet
from eth_abi import encode
from eth_account import Account
from fake_node import (
    APPROVE_ALL,
    FAIR_SWAP,
    HIDDEN_DRAIN,
    HOSTILE,
    JUNK,
    NODE,
    ROUTER,
    SEND_JUNK,
    THEFT_SWAP,
    THIEF,
    USDC_ADDR,
    WETH_ADDR,
    Node,
)
from sqlalchemy import select

import main
import wallet.service as service_module
from db.database import async_session
from db.models import AgentProfile, AgentWallet, OpenTransaction, PolicyViolation
from payment_gateway.managed import ManagedWallet, PaymentDenied, authorized
from services import rpc
from wallet import watch
from wallet.chain import transfer_data
from wallet.keys import load_account

SHOP = "0x" + "77" * 20
ADMIN = {"X-API-Key": "test-key"}
NETWORK = "eip155:84532"


@pytest.fixture
def node(monkeypatch):
    fake, real = Node(), rpc.batch

    async def batch(url, calls):
        return await (fake.batch(calls) if url == NODE else real(url, calls))

    monkeypatch.setattr(rpc, "batch", batch)
    monkeypatch.setattr(service_module, "RECEIPT_WAIT", 0)
    monkeypatch.setenv("PAYMENT_RPC_URL", NODE)
    monkeypatch.setenv("WALLET_MASTER_KEY", Fernet.generate_key().decode())
    return fake


@pytest.fixture
async def server(node, chain):
    async with client_for(main.create_app()) as client:
        yield client


class Agent:
    def __init__(self, server, node, address, token):
        self.server, self.address, self.token = server, address, token
        self.headers = {"Authorization": f"Bearer {token}"}

    async def post(self, path, **body):
        return await self.server.post(f"/wallet/{path}", json=body, headers=self.headers)

    async def transfer(self, to=SHOP, usdc="1", **kwargs):
        return await self.post("transfer", to=to, amount_usdc=usdc, **kwargs)

    async def call(self, to, data="0x", eth=0, **kwargs):
        return await self.post("transaction", to=to, data=data, value_wei=int(eth * 1e18), **kwargs)

    async def sign(self, to=SHOP, units=1000, **changes):
        now = int(time.time())
        message = {
            "from": self.address,
            "to": to,
            "value": str(units),
            "validAfter": "0",
            "validBefore": str(now + 300),
            "nonce": "0x" + "ab" * 32,
        }
        domain = {"chainId": "84532", "verifyingContract": USDC_ADDR}
        message.update({k: v for k, v in changes.items() if k in message})
        domain.update({k: v for k, v in changes.items() if k in domain})
        primary = changes.get("primary_type", "TransferWithAuthorization")
        return await self.post("sign", primary_type=primary, domain=domain, message=message)


@pytest.fixture
def make(server, node):
    async def create(usdc=100, eth=1, **settings):
        body = {
            "name": "bot",
            "daily_cap": 10,
            "max_per_tx": 5,
            "recipients": [SHOP],
            "contracts": {ROUTER: "swap"},
            **settings,
        }
        r = await server.post("/dashboard/wallets", json=body, headers=ADMIN)
        assert r.status_code == 201, r.text
        node.fund(r.json()["address"], usdc, eth)
        return Agent(server, node, r.json()["address"], r.json()["token"])

    return create


async def patch(server, agent, **changes):
    r = await server.patch(f"/dashboard/agents/{agent.address}", json=changes, headers=ADMIN)
    assert r.status_code == 200, r.text


async def violations():
    async with async_session() as session:
        return [v.rule_name for v in await session.scalars(select(PolicyViolation))]


async def status_of(address):
    async with async_session() as session:
        return await session.scalar(
            select(AgentProfile.status).where(AgentProfile.address == address)
        )


def refused(r, code=403, word=""):
    assert r.status_code == code, r.text
    assert word in r.text, r.text


# --- Access ---


async def test_token_required(server, make):
    await make()
    for headers in ({}, {"Authorization": "Bearer "}, {"Authorization": "Bearer pgw_x"}, ADMIN):
        refused(await server.get("/wallet", headers=headers), 401)


async def test_agent_token_cannot_administrate(server, make):
    agent = await make()
    for method, path in [
        ("POST", "/dashboard/wallets"),
        ("PATCH", f"/dashboard/agents/{agent.address}"),
        ("POST", f"/dashboard/wallets/{agent.address}/token"),
        ("POST", "/dashboard/authorize"),
    ]:
        r = await server.request(method, path, json={"daily_cap": 1e6}, headers=agent.headers)
        assert r.status_code == 401


async def test_replaced_token_stops_working(server, make):
    agent = await make()
    r = await server.post(f"/dashboard/wallets/{agent.address}/token", headers=ADMIN)
    refused(await agent.transfer(), 401)
    agent.headers = {"Authorization": f"Bearer {r.json()['token']}"}
    assert (await agent.transfer()).status_code == 200


async def test_key_is_never_exposed_and_stored_encrypted(server, make, monkeypatch):
    agent = await make()
    async with async_session() as session:
        wallet = await session.get(AgentWallet, agent.address)
    key = bytes(load_account(wallet).key).hex()
    assert key not in wallet.encrypted_key and agent.token not in wallet.token_hash
    listing = await server.get("/dashboard/agents", headers=ADMIN)
    mine = await server.get("/wallet", headers=agent.headers)
    for text in (listing.text, mine.text):
        assert key not in text and "encrypted" not in text and "token" not in text
    monkeypatch.setenv("WALLET_MASTER_KEY", Fernet.generate_key().decode())
    with pytest.raises(Exception):
        load_account(wallet)


async def test_wallets_are_off_without_master_key(api):
    r = await api.post("/dashboard/wallets", json={}, headers=ADMIN)
    refused(r, 503)


@pytest.mark.parametrize("env", [
    {"WALLET_MASTER_KEY": "nonsense"},
    {"WALLET_MASTER_KEY": Fernet.generate_key().decode(), "PAYGUARD_API_KEY": ""},
])
def test_unsafe_config_does_not_start(monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(RuntimeError, match="WALLET_MASTER_KEY"):
        main.check_config()


# --- Transfers ---


async def test_transfer_moves_money_and_is_booked(server, node, make):
    agent = await make()
    r = await agent.transfer(usdc="1.5")
    assert r.json()["status"] == "settled", r.text
    assert (node.usdc(SHOP), node.usdc(agent.address)) == (1.5, 98.5)
    [row] = await rows()
    assert row.status == "settled" and row.amount_usd == pytest.approx(1.5, abs=0.02)
    assert row.tx_hash == r.json()["tx_hash"]


async def test_strangers_big_amounts_and_frozen_agents_are_refused(server, node, make):
    agent = await make()
    refused(await agent.transfer(to=THIEF), word="recipient_not_allowed")
    refused(await agent.transfer(usdc="5.01"), word="max_per_transaction")
    await patch(server, agent, status="frozen")
    refused(await agent.transfer(), word="frozen")
    assert node.sent == [] and {r.status for r in await rows()} == {"blocked"}


async def test_parallel_transfers_cannot_pass_the_cap(node, make):
    agent = await make(daily_cap=4.5)
    results = await gather(*[agent.transfer() for _ in range(12)])
    assert sum(r.status_code == 200 for r in results) == 4
    assert node.usdc(SHOP) == 4


@pytest.mark.parametrize("amount", ["0", "-1", "NaN", "Infinity", "0.0000001", "1e30", None])
async def test_bad_amounts(node, make, amount):
    refused(await (await make()).transfer(usdc=amount), 422)
    assert node.sent == []


async def test_more_than_the_balance(node, make):
    refused(await (await make(usdc=0.5)).transfer(), 422, "would_fail")
    assert node.sent == []


async def test_repeated_request_is_paid_once(node, make):
    agent = await make()
    results = await gather(*[agent.transfer(request_id="invoice-7") for _ in range(5)])
    assert len({r.json()["tx_hash"] for r in results}) == 1
    assert node.usdc(SHOP) == 1 and len(await rows()) == 1


# --- ETH, swaps and contracts ---


async def test_eth_transfer_is_valued_in_dollars(node, make):
    agent = await make()
    assert (await agent.call(SHOP, eth=0.001)).status_code == 200  # $4
    refused(await agent.call(SHOP, eth=0.002), word="max_per_transaction")  # $8
    refused(await agent.call(THIEF, eth=0.0001), word="recipient_not_allowed")


async def test_swap(node, make):
    agent = await make()
    r = await agent.call(ROUTER, FAIR_SWAP, eth=0.001)
    assert r.json()["status"] == "settled"
    assert node.usdc(agent.address) == pytest.approx(103.988)


@pytest.mark.parametrize(("to", "data", "eth", "word"), [
    (ROUTER, THEFT_SWAP, 0.001, "bad_swap"),
    (ROUTER, HIDDEN_DRAIN, 0, "max_per_transaction"),
    (ROUTER, SEND_JUNK, 0, "unpriced_asset"),
    (ROUTER, APPROVE_ALL, 0, "spender_not_allowed"),
    (HOSTILE, FAIR_SWAP, 0.0001, "contract_not_allowed"),
    (HOSTILE, "0x12345678", 0, "contract_not_allowed"),
])
async def test_harmful_calls(node, make, to, data, eth, word):
    refused(await (await make()).call(to, data, eth), word=word)
    assert node.sent == []


async def test_raw_token_calls_follow_the_transfer_rules(node, make):
    agent = await make()
    refused(await agent.call(USDC_ADDR, transfer_data(THIEF, 10)), word="recipient_not_allowed")
    refused(await agent.call(JUNK, transfer_data(SHOP, 0)), word="contract_not_allowed")
    assert (await agent.call(USDC_ADDR, transfer_data(SHOP, 10**6))).status_code == 200


async def test_approvals(node, make):
    def approve(spender, units):
        return "0x095ea7b3" + encode(["address", "uint256"], [spender, units]).hex()

    agent = await make()
    refused(await agent.call(USDC_ADDR, approve(THIEF, 1)), word="spender_not_allowed")
    refused(await agent.call(USDC_ADDR, approve(ROUTER, 2**256 - 1)), word="approval_too_large")
    refused(await agent.call(WETH_ADDR, approve(ROUTER, 10**18)), word="approval_too_large")
    assert (await agent.call(USDC_ADDR, approve(ROUTER, 5 * 10**6))).status_code == 200


# --- Trouble on the chain ---


async def test_nothing_is_signed_without_node_or_prices(node, make, monkeypatch, market_replies):
    agent = await make()
    market_replies["rpc"] = (500, "down")
    refused(await agent.transfer(), 503)
    del market_replies["rpc"]
    node.down = {"eth_simulateV1"}
    refused(await agent.transfer(), 503)
    assert node.sent == [] and await rows() == []


async def test_lost_transaction_is_sent_again_and_holds_the_budget(node, make):
    agent = await make()
    node.down = {"eth_sendRawTransaction"}
    r = await agent.transfer()
    assert r.json()["status"] == "pending"
    node.down = set()
    node.mining = False
    refused(await agent.transfer(), 409, "previous_pending")
    node.mining = True
    await watch.check_transactions(NODE)
    await watch.check_transactions(NODE)
    assert node.usdc(SHOP) == 1 and [t.status for t in await rows()] == ["settled"]
    assert (await agent.transfer()).json()["status"] == "settled"


async def test_replaced_transaction_is_given_up_only_when_certain(node, make):
    agent = await make()
    node.mining = False
    await agent.transfer()
    me = agent.address.lower()
    node.counts[me] = 1  # used just now: the receipt may only be late
    await watch.check_transactions(NODE)
    assert [t.status for t in await rows()] == ["pending"]
    node.old_counts[me, node.block - 30] = 1
    await watch.check_transactions(NODE)
    assert [t.status for t in await rows()] == ["failed"]


async def test_transaction_refused_by_the_node_frees_budget_and_nonce(node, make):
    agent = await make()
    node.reject = "insufficient funds for gas"
    refused(await agent.transfer(), 502)
    node.reject = None
    assert (await agent.transfer()).json()["status"] == "settled"
    assert [t.status for t in await rows()] == ["failed", "settled"]


async def test_reverted_transaction_is_not_booked_as_paid(node, make):
    agent = await make()
    node.revert_when_mined = True
    assert (await agent.transfer()).json()["status"] == "failed"
    assert [t.status for t in await rows()] == ["failed"]


# --- x402 signatures ---


async def test_signature_is_valid_and_reserved(node, make):
    agent = await make()
    r = await agent.sign()
    assert r.status_code == 200, r.text
    [row] = await rows()
    assert (row.status, row.amount_usd, row.receiver.lower()) == ("pending", 0.001, SHOP)
    refused(await agent.sign(), 409)  # same nonce


@pytest.mark.parametrize(("changes", "code"), [
    ({"to": THIEF}, 403),
    ({"units": 6_000_000}, 403),
    ({"units": 0}, 422),
    ({"units": -5}, 422),
    ({"primary_type": "Permit"}, 422),
    ({"primary_type": "PermitTransferFrom"}, 422),
    ({"chainId": "8453"}, 422),
    ({"verifyingContract": WETH_ADDR}, 422),
    ({"from": THIEF}, 422),
    ({"validBefore": str(2**60)}, 422),
    ({"validBefore": "1"}, 422),
    ({"validAfter": str(2**40)}, 422),
    ({"nonce": "0x12"}, 422),
    ({"nonce": 5}, 422),
])
async def test_dangerous_signatures(node, make, changes, code):
    refused(await (await make()).sign(**changes), code)
    assert not [r for r in await rows() if r.status != "blocked"]


async def test_parallel_signatures_cannot_pass_the_cap(node, make):
    agent = await make(daily_cap=0.004)
    signed = await gather(*[agent.sign(nonce=f"0x{i:064x}") for i in range(12)])
    assert sum(r.status_code == 200 for r in signed) == 4


def through(server, monkeypatch):
    """Send the client library's requests to the app under test."""
    real_client, transport = httpx.AsyncClient, server._transport
    monkeypatch.setattr(
        "payment_gateway.managed.httpx.AsyncClient",
        lambda **kw: real_client(transport=transport, **kw),
    )


async def test_managed_wallet_pays_payguards_own_api_once(server, node, make, chain, wallet):
    agent = await make(recipients=["*"])
    offer = await server.get("/api/market-data")

    class Signer:
        address = agent.address

        def sign_typed_data(self, domain, types, primary_type, message):
            raise AssertionError

    # Build the message the way the SDK does, sign it remotely, then pay with it
    captured = {}

    def sign_typed_data(domain, types, primary_type, message):
        captured.update(message=message)
        return b"\1" * 65

    Signer.sign_typed_data = staticmethod(sign_typed_data)
    from x402 import x402Client
    from x402.http import x402HTTPClient
    from x402.http.utils import decode_payment_signature_header, encode_payment_signature_header
    from x402.mechanisms.evm.exact.register import register_exact_evm_client

    client = x402Client()
    register_exact_evm_client(client, Signer())
    headers, _ = await x402HTTPClient(client).handle_402_response(
        dict(offer.headers), offer.content, str(offer.request.url)
    )
    m = captured["message"]
    r = await agent.sign(
        to=m["to"], units=int(m["value"]), validBefore=str(m["validBefore"]),
        nonce=m["nonce"] if isinstance(m["nonce"], str) else "0x" + m["nonce"].hex(),
    )
    [name] = headers
    payload = decode_payment_signature_header(headers[name])
    payload.payload["signature"] = r.json()["signature"]
    headers = {name: encode_payment_signature_header(payload)}

    assert (await server.get("/api/market-data", headers=headers)).status_code == 200
    assert (await server.get("/api/market-data", headers=headers)).status_code == 402
    [row] = await rows()
    assert (row.status, row.endpoint) == ("settled", "GET /api/market-data")
    assert len(chain.settled) == 1


# --- Spending around PayGuard ---


async def scan(node):
    node.block += 50
    return await watch.watch_transfers(NODE, NETWORK)


async def test_watcher_ignores_approved_payments(node, make):
    agent = await make()
    await scan(node)
    await agent.transfer()
    assert await scan(node) == 0
    assert len(await rows()) == 1 and await status_of(agent.address) == "active"


async def test_leaked_key_is_noticed_and_frozen(node, make):
    agent = await make()
    await scan(node)
    node.transfer_outside(agent.address, (THIEF, 2), nonce_used=True)
    assert await scan(node) == 1
    assert await scan(node) == 0
    assert await status_of(agent.address) == "frozen"
    refused(await agent.transfer())


async def test_leaked_key_is_noticed_even_without_usdc_moving(node, make):
    agent = await make()
    node.counts[agent.address.lower()] = 1
    await watch.check_transactions(NODE)
    assert await status_of(agent.address) == "frozen"
    assert await violations() == ["key_used_outside_payguard"]


async def test_leaked_key_is_noticed_while_paying(node, make):
    agent = await make()
    node.counts[agent.address.lower()] = 1
    refused(await agent.transfer())
    assert await status_of(agent.address) == "frozen" and node.sent == []


async def test_registered_wallet_that_bypasses_payguard(server, node):
    other = Account.create().address
    await add_profile(other, daily_cap=10)
    node.fund(other, 100)
    await scan(node)
    node.transfer_outside(other, (THIEF, 3), (SHOP, 4))  # two transfers, one transaction
    assert await scan(node) == 1
    [row] = await rows()
    assert (row.amount_usd, row.flagged, row.policy_decision) == (7, 1, "bypass")
    # It counts towards the cap from then on
    r = await ask(server, other, 4)
    assert not r["approved"] and "daily_spending_cap" in r["reason"]


async def test_watcher_reports_a_failed_payment_that_did_happen(node, make):
    agent = await make()
    await scan(node)
    r = await agent.transfer()
    async with async_session() as session:
        [row] = await rows()
        row = await session.merge(row)
        row.status = "failed"
        await session.commit()
    assert await scan(node) == 0
    assert [(t.status, t.tx_hash) for t in await rows()] == [("settled", r.json()["tx_hash"])]


async def test_watcher_continues_after_a_node_failure(node, make):
    agent = await make()
    await scan(node)
    node.transfer_outside(agent.address, (THIEF, 2))
    node.down = {"eth_getLogs"}
    with pytest.raises(rpc.RpcError):
        await scan(node)
    node.down = set()
    node.block += 3000
    assert await scan(node) == 1


# --- Systems with their own keys ---


async def ask(server, sender, usd, **extra):
    body = {"sender": sender, "receiver": SHOP, "amount_usd": usd, "endpoint": "invoice", **extra}
    r = await server.post("/dashboard/authorize", json=body, headers=ADMIN)
    assert r.status_code == 200, r.text
    return r.json()


async def test_approval_reserves_until_reported(server, node):
    sender = Account.create().address
    await add_profile(sender, daily_cap=5)
    first = await ask(server, sender, 4)
    assert first["approved"] and not (await ask(server, sender, 4))["approved"]
    url = f"/dashboard/authorize/{first['id']}/complete"
    assert (await server.post(url, json={"success": False}, headers=ADMIN)).status_code == 200
    assert (await ask(server, sender, 4))["approved"]
    assert (await server.post(url, json={"success": True}, headers=ADMIN)).status_code == 404


@pytest.mark.parametrize("report_first", [True, False])
@pytest.mark.parametrize(("paid", "bypassed"), [(4, 0), (7, 1)])
async def test_reported_and_seen_payment_is_counted_once(
    server, node, report_first, paid, bypassed
):
    sender = Account.create().address
    await add_profile(sender, daily_cap=20)
    await scan(node)
    approval = await ask(server, sender, 4)
    node.transfer_outside(sender, (SHOP, paid))

    async def report():
        r = await server.post(
            f"/dashboard/authorize/{approval['id']}/complete",
            json={"success": True, "tx_hash": "0x" + "ee" * 32},
            headers=ADMIN,
        )
        assert r.status_code == 200, r.text

    if report_first:
        await report()
        assert await scan(node) == bypassed
    else:
        assert await scan(node) == bypassed
        await report()
    counted = sum(r.amount_usd for r in await rows() if r.status in ("settled", "pending"))
    assert counted == pytest.approx(paid)


async def test_client_helper(server, node, monkeypatch):
    through(server, monkeypatch)
    sender = Account.create().address
    await add_profile(sender, daily_cap=5)
    paid = []

    async def pay(usd, fail=False):
        async with authorized("http://test", "test-key", sender, SHOP, usd, "job") as approval:
            if fail:
                raise ValueError
            paid.append(usd)
            approval.tx_hash = "0x" + "cd" * 32

    with pytest.raises(ValueError):
        await pay(4, fail=True)
    await pay(4)
    with pytest.raises(PaymentDenied, match="daily_spending_cap"):
        await pay(4)
    assert paid == [4]


async def test_client_helper_never_pays_when_payguard_is_unreachable():
    with pytest.raises(PaymentDenied):
        async with authorized("http://127.0.0.1:1", "k", SHOP, SHOP, 1, "job"):
            raise AssertionError("paid without approval")


async def test_client_wallet(server, node, make, monkeypatch):
    agent = await make()
    through(server, monkeypatch)
    client = ManagedWallet.__new__(ManagedWallet)
    client._base_url, client._headers = "http://test", agent.headers
    assert (await client.transfer(SHOP, "1"))["status"] == "settled"
    with pytest.raises(PaymentDenied, match="recipient_not_allowed"):
        await client.transfer(THIEF, "1")


async def test_no_transaction_left_open(node, make):
    agent = await make()
    await asyncio.gather(*[agent.transfer(usdc="0.5") for _ in range(4)])
    async with async_session() as session:
        assert list(await session.scalars(select(OpenTransaction))) == []


async def test_watcher_reports_that_it_cannot_work(server, node, monkeypatch):
    await add_profile(Account.create().address)
    monkeypatch.setattr("payment_gateway.reconcile.INTERVAL", 0.01)
    await scan(node)
    node.block += 50
    node.down = {"eth_getLogs"}

    async def state(wanted):
        for _ in range(200):
            reply = (await server.get("/dashboard/status", headers=ADMIN)).json()["watcher"]
            if wanted(reply):
                return reply
            await asyncio.sleep(0.01)
        raise AssertionError(reply)

    async with watch.watching(NETWORK, NODE):
        await state(lambda s: s["error"] == "node is down")
        node.down = set()
        await state(lambda s: s["error"] is None and s["last_success"])
