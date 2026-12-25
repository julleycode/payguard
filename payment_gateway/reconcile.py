"""
Settles the books for payments whose outcome is unknown.

A slow chain, a timeout or a crash can leave a row "pending" although the money moved, or the
reverse. USDC records every used authorization, so the chain has the answer:
  used                 -> the transfer happened: "settled"
  unused and expired   -> it can never happen: "failed", and the reserved spend is released
  unused, still valid  -> ask again later

(An authorization its owner cancelled also reads as used. It then counts towards that agent's
own cap, which is the safe side.)
"""

import asyncio
import hashlib
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from eth_abi import encode
from sqlalchemy import delete, func, select, update

from db.database import SERVERLESS, async_session
from db.models import AgentProfile, OpenSettlement, OpenTransaction, Transaction
from services import rpc

load_dotenv()

logger = logging.getLogger("payguard.reconcile")

INTERVAL = float(os.getenv("RECONCILE_INTERVAL_SECONDS", "60"))
BATCH = 50
PUBLIC_RPC = {
    "eip155:8453": "https://mainnet.base.org",
    "eip155:84532": "https://sepolia.base.org",
}
LAG_MARGIN = 60  # seconds; the state may come from a node behind the one that gave the time
AUTHORIZATION_STATE = "0xe94a0102"  # authorizationState(address,bytes32)


def payment_key(payer: str, nonce: str) -> str:
    """Stable ID of a signed USDC payment, however its parts are spelled."""
    key = f"{payer}:0x{nonce.lower().removeprefix('0x')}".lower()
    return "0x" + hashlib.sha256(key.encode()).hexdigest()


async def close_payment(pid: str, status: str, tx_hash: str | None = None) -> bool:
    """Move a pending payment to its final status, once. False if it was not pending."""
    async with async_session() as session:
        found = await session.execute(
            select(Transaction).where(Transaction.tx_hash == pid, Transaction.status == "pending")
        )
        tx = found.scalars().first()
        if tx is None:
            return False
        # Conditional, because another process may be closing the same payment
        changed = await session.execute(
            update(Transaction)
            .where(Transaction.id == tx.id, Transaction.status == "pending")
            .values(status=status, tx_hash=tx_hash or pid)
            .execution_options(synchronize_session=False)
        )
        if not changed.rowcount:
            return False
        if status == "settled":
            await session.execute(
                update(AgentProfile)
                .where(func.lower(AgentProfile.address) == tx.sender.lower())
                .values(
                    total_spent=func.coalesce(AgentProfile.total_spent, 0) + tx.amount_usd,
                    total_transactions=func.coalesce(AgentProfile.total_transactions, 0) + 1,
                )
            )
        await session.execute(delete(OpenSettlement).where(OpenSettlement.pid == pid))
        await session.execute(delete(OpenTransaction).where(OpenTransaction.tx_hash == pid))
        await session.commit()
        return True


async def reconcile(rpc_url: str) -> int:
    """Check old pending payments on chain. Returns how many were closed."""
    now = datetime.now(timezone.utc)
    async with async_session() as session:
        result = await session.execute(
            select(OpenSettlement)
            .join(Transaction, Transaction.tx_hash == OpenSettlement.pid)
            .where(
                Transaction.status == "pending",
                Transaction.timestamp < now - timedelta(seconds=2 * INTERVAL),
            )
            # Expired ones first: they always close, so long-lived ones cannot crowd them out
            .order_by(OpenSettlement.valid_before)
            .limit(BATCH)
        )
        waiting = list(result.scalars())
    if not waiting:
        return 0

    # The block is read first. If an authorization has expired by then and is still unused
    # afterwards, no later block can use it.
    [block] = await rpc.batch(rpc_url, [("eth_getBlockByNumber", ["latest", False])])
    chain_time = int(block["timestamp"], 16)
    states = await rpc.batch(
        rpc_url,
        [
            rpc.eth_call(
                p.asset,
                AUTHORIZATION_STATE
                + encode(["address", "bytes32"], [p.payer, bytes.fromhex(p.nonce)]).hex(),
            )
            for p in waiting
        ],
    )
    closed = 0
    for payment, state in zip(waiting, states, strict=True):
        if len(state) != 66:
            raise rpc.RpcError(f"{payment.asset} did not answer; is this the right network?")
        if int(state, 16):
            status = "settled"
        elif chain_time > payment.valid_before + LAG_MARGIN:
            status = "failed"
        else:
            continue
        if await close_payment(payment.pid, status):
            closed += 1
            logger.warning("Payment %s closed from chain state: %s", payment.pid, status)
    return closed


def payment_rpc_url(network: str) -> str | None:
    return os.getenv("PAYMENT_RPC_URL") or PUBLIC_RPC.get(network)


async def _loop(rpc_url: str) -> None:
    while True:
        await asyncio.sleep(INTERVAL)
        try:
            await reconcile(rpc_url)
        except Exception as e:
            logger.warning("Could not check pending payments, will retry: %r", e)


@asynccontextmanager
async def reconciling(network: str):
    rpc_url = payment_rpc_url(network)
    if SERVERLESS:
        yield
        return
    if not rpc_url:
        logger.warning("Set PAYMENT_RPC_URL to resolve pending payments on %s", network)
        yield
        return
    task = asyncio.create_task(_loop(rpc_url))
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
