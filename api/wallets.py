"""
Managed wallets.

/dashboard/... is for operators (API key). /wallet is for agents (their own token), which can
only ask for payments, never change limits.
"""

import os
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import delete, func, select, update

from api.auth import require_api_key
from api.routes import EvaluateRequest, orchestrator
from db.database import async_session
from db.locks import sender_lock
from db.models import (
    COUNTED_STATUSES,
    AgentProfile,
    AgentWallet,
    Approval,
    DecisionReceipt,
    Setting,
    Transaction,
)
from engine.rules import payments_stopped
from payment_gateway import receipts
from payment_gateway.decision import APPROVAL_HOURS, OUTGOING_POLICY, decide_and_record
from payment_gateway.monitor import normalize_address
from payment_gateway.reconcile import close_payment
from services import rpc
from services.market import MarketDataError
from wallet import keys, watch
from wallet.chain import PERMIT2
from wallet.service import WalletError, WalletService, new_external_id


def _address(value: str) -> str:
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", value):
        raise ValueError("must be a 0x address")
    return value.lower()


Address = Annotated[str, AfterValidator(_address)]
Recipients = Annotated[list[Address | Literal["*"]], Field(max_length=1000)]


def _no_permit2(contracts: dict) -> dict:
    if PERMIT2 in contracts:
        raise ValueError("Permit2 can hand tokens to anyone, so it cannot be allowed")
    return contracts


Contracts = Annotated[
    dict[Address, Literal["swap", "pay"]], Field(max_length=200), AfterValidator(_no_permit2)
]
Limit = Annotated[float, Field(ge=0, le=1e9, allow_inf_nan=False)]
RequestId = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[\w.:-]+$")]

admin = APIRouter(prefix="/dashboard", dependencies=[Depends(require_api_key)])
agent = APIRouter(prefix="/wallet")


# --- Operators ---


class NewWallet(BaseModel):
    name: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]*$")
    daily_cap: Limit
    max_per_tx: Limit
    recipients: Recipients = []
    contracts: Contracts = {}
    approve_above: Limit | None = None


class AgentChange(BaseModel):
    status: Literal["active", "frozen", "suspended"] | None = None
    daily_cap: Limit | None = None
    max_per_tx: Limit | None = None
    recipients: Recipients | None = None
    contracts: Contracts | None = None
    approve_above: Limit | None = None  # send null to switch it off


WALLET_FIELDS = ("recipients", "contracts", "approve_above")


def _service(request: Request) -> WalletService:
    service = getattr(request.app.state, "wallets", None)
    if service is None:
        raise HTTPException(503, "Managed wallets are off; set WALLET_MASTER_KEY")
    return service


@admin.post("/wallets", status_code=201, dependencies=[Depends(_service)])
async def create_wallet(body: NewWallet):
    address, token = await keys.create_wallet(**body.model_dump())
    return {"address": address, "token": token, "note": "The token is shown only once"}


@admin.post("/wallets/{address}/token", dependencies=[Depends(_service)])
async def replace_token(address: str):
    """Give the agent a new token. The old one stops working at once."""
    token, digest = keys.new_token()
    async with async_session() as session:
        changed = await session.execute(
            update(AgentWallet)
            .where(AgentWallet.address == normalize_address(address))
            .values(token_hash=digest)
        )
        await session.commit()
    if not changed.rowcount:
        raise HTTPException(404, "No such wallet")
    return {"token": token}


@admin.patch("/agents/{address}")
async def change_agent(address: str, body: AgentChange):
    address = normalize_address(address)
    sent = body.model_dump(exclude_unset=True)
    changes = {k: v for k, v in sent.items() if v is not None or k == "approve_above"}
    lists = {k: changes.pop(k) for k in WALLET_FIELDS if k in changes}
    async with async_session() as session:
        result = await session.execute(
            select(AgentProfile).where(func.lower(AgentProfile.address) == address.lower())
        )
        profile = result.scalars().first()
        if profile is None:
            raise HTTPException(404, "No such agent")
        for key, value in changes.items():
            setattr(profile, key, value)
        if lists:
            wallet = await session.get(AgentWallet, address)
            if wallet is None:
                raise HTTPException(422, "Only managed wallets have these settings")
            for key, value in lists.items():
                setattr(wallet, key, value)
        await session.commit()
    return {"address": address, **changes, **lists}


@admin.get("/status")
async def status(request: Request):
    return {
        "stopped": await payments_stopped(),
        "network": os.getenv("NETWORK", "eip155:84532"),
        "testnet_mode": os.getenv("TESTNET_MODE", "true").lower() == "true",
        "watcher": await watch.current_state(),  # whether spending outside PayGuard is being detected
        "wallets_enabled": getattr(request.app.state, "wallets", None) is not None,
        "receipt_key": receipts.public_key(),
    }


class Stop(BaseModel):
    stopped: bool


@admin.post("/stop")
async def stop(body: Stop):
    """Emergency stop: denies every payment of every agent until it is lifted."""
    async with async_session() as session:
        if body.stopped:
            await session.merge(Setting(key="stopped", value="1"))
        else:
            await session.execute(delete(Setting).where(Setting.key == "stopped"))
        await session.commit()
    return {"stopped": body.stopped}


# --- Payments that wait for a person ---


@admin.get("/approvals")
async def approvals():
    since = datetime.now(timezone.utc) - timedelta(hours=APPROVAL_HOURS)
    async with async_session() as session:
        waiting = await session.scalars(
            select(Approval)
            .where(Approval.status == "waiting", Approval.created_at > since)
            .order_by(Approval.created_at)
            .limit(100)
        )
        return [
            {
                "id": a.id,
                "created_at": a.created_at.isoformat(),
                "address": a.address,
                "action": a.action,
                "receiver": a.receiver,
                "amount_usd": a.amount_usd,
            }
            for a in waiting
        ]


class Answer(BaseModel):
    approve: bool


@admin.post("/approvals/{approval_id}")
async def answer(approval_id: str, body: Answer):
    since = datetime.now(timezone.utc) - timedelta(hours=APPROVAL_HOURS)
    status = "approved" if body.approve else "denied"
    async with async_session() as session:
        changed = await session.execute(
            update(Approval)
            .where(
                Approval.id == approval_id,
                Approval.status == "waiting",
                Approval.created_at > since,
            )
            .values(status=status)
        )
        await session.commit()
    if not changed.rowcount:
        raise HTTPException(404, "Not waiting: it was answered already or has expired")
    return {"status": status}


# --- Proof ---


@admin.get("/receipts/{address}")
async def agent_receipts(address: str):
    """Every decision about an agent, signed. Check it with scripts/verify_receipts.py."""
    return await receipts.export(normalize_address(address))


@admin.get("/receipts/{address}/check")
async def check_receipts(address: str):
    return receipts.verify(await receipts.export(normalize_address(address)))


# --- Other systems that hold their own keys ---


class Outcome(BaseModel):
    success: bool
    tx_hash: str | None = Field(None, pattern=r"^0x[0-9a-f]{64}$")


@admin.post("/authorize")
async def authorize(body: EvaluateRequest):
    """Ask before paying. An approval reserves the amount until /complete is called."""
    tx_data = body.to_transaction()
    pid = new_external_id()
    async with sender_lock(tx_data["sender"]):
        denial = await decide_and_record(orchestrator, tx_data, pid, policy=OUTGOING_POLICY)
    return {"approved": denial is None, "id": pid if denial is None else None, "reason": denial}


@admin.post("/authorize/{pid}/complete")
async def complete(pid: Annotated[str, Field(pattern=r"^ext-[0-9a-f]{32}$")], body: Outcome):
    """Report what happened: confirms the spend, or releases it."""
    status = "settled" if body.success else "failed"
    if body.success and body.tx_hash:
        async with async_session() as session:
            row = await session.scalar(
                select(Transaction)
                .join(DecisionReceipt, DecisionReceipt.transaction_id == Transaction.id)
                .where(DecisionReceipt.payment_id == pid)
            )
            if row and row.tx_hash == body.tx_hash and row.status == "settled":
                return {"status": status}  # the chain watcher was first
            seen = row and await session.scalar(
                select(Transaction.id)
                .where(
                    Transaction.tx_hash == body.tx_hash,
                    Transaction.method == "OUTSIDE",
                    Transaction.sender == row.sender,
                )
                .limit(1)
            )
        if seen:
            # The watcher was first and booked the real amount, so release the reservation
            await close_payment(pid, "failed")
            return {"status": status}
    if not await close_payment(pid, status, body.tx_hash if body.success else None):
        raise HTTPException(404, "No open approval with this ID")
    return {"status": status}


# --- Agents ---


async def current_wallet(authorization: str = Header("")) -> AgentWallet:
    scheme, _, token = authorization.partition(" ")
    wallet = await keys.wallet_by_token(token) if scheme.lower() == "bearer" and token else None
    if wallet is None:
        raise HTTPException(401, "Invalid or missing wallet token")
    return wallet


Wallet = Annotated[AgentWallet, Depends(current_wallet)]
Service = Annotated[WalletService, Depends(_service)]


class TypedData(BaseModel):
    domain: dict
    primary_type: str = Field(max_length=100)
    message: dict


class Transfer(BaseModel):
    to: Address
    amount_usdc: Decimal = Field(gt=0, le=10**9, decimal_places=6, allow_inf_nan=False)
    request_id: RequestId | None = None


class Call(BaseModel):
    to: Address
    value_wei: int = Field(0, ge=0, lt=2**128)
    data: str = Field("0x", max_length=50_000, pattern=r"^0x([0-9a-fA-F]{2})*$")
    request_id: RequestId | None = None


@agent.get("")
async def show(wallet: Wallet, service: Service):
    async with async_session() as session:
        profile = await session.scalar(
            select(AgentProfile).where(AgentProfile.address == wallet.address)
        )
        today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        spent = await session.scalar(
            select(func.coalesce(func.sum(Transaction.amount_usd), 0.0)).where(
                Transaction.sender == wallet.address,
                Transaction.timestamp >= today,
                Transaction.status.in_(COUNTED_STATUSES),
            )
        )
    return {
        "address": wallet.address,
        "network": service.network,
        "status": profile.status,
        "daily_cap": profile.daily_cap,
        "max_per_tx": profile.max_per_tx,
        "approve_above": wallet.approve_above,
        "spent_today": round(spent, 6),
        "recipients": wallet.recipients,
        "contracts": wallet.contracts,
    }


@agent.post("/sign")
async def sign(body: TypedData, wallet: Wallet, service: Service):
    """Sign an x402 payment."""
    signature = await service.sign_payment(wallet, body.primary_type, body.domain, body.message)
    return {"signature": signature}


@agent.post("/transfer")
async def transfer(body: Transfer, wallet: Wallet, service: Service):
    """Send USDC."""
    units = int(body.amount_usdc * 10**6)
    return await service.transfer(wallet, body.to, units, body.request_id)


@agent.post("/transaction")
async def transaction(body: Call, wallet: Wallet, service: Service):
    """Send ETH or call a contract, for example to swap."""
    return await service.send(
        wallet, body.to, body.value_wei, body.data.lower(), body.request_id
    )


def add_error_handlers(app) -> None:
    @app.exception_handler(WalletError)
    async def _wallet_error(_request, exc):
        body = {"error": exc.code, "reason": exc.reason, **exc.extra}
        return JSONResponse(body, status_code=exc.status)

    @app.exception_handler(rpc.Rejected)
    async def _rejected(_request, exc):
        return JSONResponse({"error": "would_fail", "reason": str(exc)}, status_code=422)

    async def _unavailable(_request, _exc):
        reason = "Cannot reach the chain or the price source, so nothing was signed"
        return JSONResponse({"error": "unavailable", "reason": reason}, status_code=503)

    app.add_exception_handler(rpc.RpcError, _unavailable)
    app.add_exception_handler(MarketDataError, _unavailable)
