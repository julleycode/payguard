"""
Finds spending that went around PayGuard.

- USDC: every transfer out of a registered agent's wallet is compared with the books. Unknown
  ones are booked, flagged, and count towards the agent's cap.
- Managed wallets: if one spent without PayGuard, or its transaction count is higher than what
  PayGuard signed, the key has leaked and the agent is frozen.

It needs a node that allows eth_getLogs. Base's public mainnet node does not.

Not seen: ETH and other tokens leaving wallets whose key PayGuard does not hold.
"""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from eth_utils import is_address
from sqlalchemy import func, or_, select, update

from db.database import SERVERLESS, async_session
from db.locks import sender_lock
from db.models import (
    COUNTED_STATUSES,
    AgentProfile,
    AgentWallet,
    ChainCursor,
    DecisionReceipt,
    OpenTransaction,
    PolicyViolation,
    Setting,
    Transaction,
)
from payment_gateway import reconcile
from payment_gateway.monitor import normalize_address
from payment_gateway.reconcile import close_payment, payment_key
from services import rpc
from wallet import chain

logger = logging.getLogger("payguard.watch")

AUTHORIZATION_USED = "0x98de503528ee59b575ef0c0a2576a82497bfc029a5685b209e9ec333479b10a5"
CONFIRMATIONS = 10
MAX_SPAN = 200  # blocks per query; the public node allows no more
MAX_QUERIES = 20  # per round
ADDRESSES_PER_QUERY = 100

# What /dashboard/status shows, so a watcher that cannot do its job does not go unnoticed
state = {"running": False, "last_success": None, "error": None}


async def freeze_for_leaked_key(address: str) -> None:
    async with async_session() as session:
        frozen = await session.execute(
            update(AgentProfile)
            .where(AgentProfile.address == address, AgentProfile.status == "active")
            .values(status="frozen")
        )
        if frozen.rowcount:
            session.add(
                PolicyViolation(
                    rule_name="key_used_outside_payguard",
                    severity="critical",
                    description="Wallet was used without PayGuard. Agent frozen; "
                    "move the funds and create a new wallet.",
                    agent_address=address,
                )
            )
            logger.critical("Key of %s was used outside PayGuard, agent frozen", address)
        await session.commit()


async def _book(network: str, sender: str, receiver: str, units: int, tx_hash: str, pids) -> bool:
    """Compare what one transaction took from an agent with the books. True if some of it was
    never approved; that part is booked and flagged."""
    async with async_session() as session:
        found = await session.scalars(
            select(Transaction).where(
                or_(
                    Transaction.tx_hash.in_([tx_hash, *pids]),
                    # A facilitator can report another hash than the one that was mined
                    Transaction.id.in_(
                        select(DecisionReceipt.transaction_id).where(
                            DecisionReceipt.payment_id.in_(pids)
                        )
                    ),
                ),
                Transaction.sender == sender,
                Transaction.status.in_((*COUNTED_STATUSES, "failed")),
            )
        )
        known = list(found)
        if not known:
            # A system with its own key may not have reported its transaction yet
            open_approvals = await session.scalars(
                select(Transaction).where(
                    Transaction.sender == sender,
                    Transaction.status.in_(("pending", "settled")),
                    Transaction.tx_hash.startswith("ext-"),
                    Transaction.timestamp > datetime.now(timezone.utc) - timedelta(days=1),
                )
            )
            for row in open_approvals:
                if (row.receiver.lower(), round(row.amount_usd * 1e6)) == (receiver.lower(), units):
                    if not await close_payment(row.tx_hash, "settled", tx_hash):
                        row.tx_hash = tx_hash  # reported as paid, but without a hash
                        await session.commit()
                    return False
        for row in known:
            if row.status == "failed":  # given up on too early; the chain is right
                row.status, row.tx_hash = "settled", tx_hash
        # Transactions PayGuard signed itself were judged as a whole, swaps and gas included
        whole = any(row.method in ("TRANSFER", "CALL") for row in known)
        extra = 0 if whole else units - sum(round(row.amount_usd * 1e6) for row in known)
        if extra > 0:
            usd = extra / 1e6
            session.add(
                Transaction(
                    timestamp=datetime.now(timezone.utc),
                    sender=sender,
                    receiver=receiver,
                    amount_usd=usd,
                    endpoint=f"OUTSIDE {receiver}",
                    method="OUTSIDE",
                    status="settled",
                    tx_hash=tx_hash,
                    network=network,
                    policy_decision="bypass",
                    policy_reason="[outside_payguard] Paid without PayGuard's approval",
                    flagged=1,
                )
            )
            session.add(
                PolicyViolation(
                    rule_name="outside_payguard",
                    severity="critical",
                    description=f"${usd:.4f} paid to {receiver} without PayGuard's approval",
                    agent_address=sender,
                )
            )
            await session.execute(
                update(AgentProfile)
                .where(AgentProfile.address == sender)
                .values(
                    total_spent=func.coalesce(AgentProfile.total_spent, 0) + usd,
                    total_transactions=func.coalesce(AgentProfile.total_transactions, 0) + 1,
                )
            )
        await session.commit()
        return extra > 0


async def watch_transfers(rpc_url: str, network: str) -> int:
    """Check new blocks. Returns the number of transfers that went around PayGuard."""
    usdc = chain.USDC[network]
    async with sender_lock(f"watch:{network}"):  # one process at a time
        async with async_session() as session:
            cursor = await session.get(ChainCursor, network)
            addresses = [
                a for a in await session.scalars(select(AgentProfile.address)) if is_address(a)
            ]
            managed = set(await session.scalars(select(AgentWallet.address)))
        [head] = await rpc.batch(rpc_url, [("eth_blockNumber", [])])
        head = int(head, 16) - CONFIRMATIONS
        start = cursor.block + 1 if cursor else head + 1  # new installs start from now
        groups = [
            ["0x" + chain.pad(a) for a in addresses[i : i + ADDRESSES_PER_QUERY]]
            for i in range(0, len(addresses), ADDRESSES_PER_QUERY)
        ]
        found, queries = 0, 0
        while start <= head and queries < MAX_QUERIES:
            end = min(start + MAX_SPAN - 1, head)
            for senders in groups:
                queries += 1
                [logs] = await rpc.batch(
                    rpc_url,
                    [
                        (
                            "eth_getLogs",
                            [
                                {
                                    "address": usdc,
                                    "fromBlock": hex(start),
                                    "toBlock": hex(end),
                                    "topics": [[chain.TRANSFER, AUTHORIZATION_USED], senders],
                                }
                            ],
                        )
                    ],
                )
                by_position = {(e["transactionHash"], int(e["logIndex"], 16)): e for e in logs}
                spent: dict[tuple[str, str], list] = {}
                for (tx_hash, index), log in by_position.items():
                    if log["topics"][0] != chain.TRANSFER or log.get("removed"):
                        continue
                    sender = normalize_address(chain.as_address(log["topics"][1]))
                    receiver = normalize_address(chain.as_address(log["topics"][2]))
                    total = spent.setdefault((tx_hash, sender), [receiver, 0, []])
                    total[1] += int(log["data"], 16)
                    # USDC logs the used authorization right before the transfer it caused
                    used = by_position.get((tx_hash, index - 1))
                    if used and used["topics"][0] == AUTHORIZATION_USED:
                        pid = payment_key(sender, used["topics"][2])
                        total[2].append(pid)
                        await close_payment(pid, "settled", tx_hash)
                for (tx_hash, sender), (receiver, units, pids) in spent.items():
                    if units and await _book(network, sender, receiver, units, tx_hash, pids):
                        found += 1
                        logger.error("%s paid outside PayGuard in %s", sender, tx_hash)
                        if sender in managed:
                            await freeze_for_leaked_key(sender)
            start = end + 1
        async with async_session() as session:
            await session.merge(ChainCursor(network=network, block=start - 1))
            await session.commit()
    return found


async def check_transactions(rpc_url: str) -> None:
    """Close or resend waiting transactions, and look for ones PayGuard did not sign."""
    async with async_session() as session:
        waiting = list(await session.scalars(select(OpenTransaction)))
    for address, tx_hash in [(tx.address, tx.tx_hash) for tx in waiting]:
        async with sender_lock(address):
            async with async_session() as session:
                tx = await session.get(OpenTransaction, tx_hash)
            # Gone if the wallet service withdrew it meanwhile: sending it would then move
            # money that is no longer booked
            if tx is None or await chain.close_if_final(rpc_url, tx):
                continue
            try:
                await chain.broadcast(rpc_url, tx)
            except rpc.Rejected as e:
                logger.error("Node refuses to resend %s: %s", tx.tx_hash, e)

    async with async_session() as session:
        addresses = list(await session.scalars(select(AgentWallet.address)))
    for i in range(0, len(addresses), 20):
        group = addresses[i : i + 20]
        counts = await rpc.batch(
            rpc_url, [("eth_getTransactionCount", [a, "latest"]) for a in group]
        )
        for address, count in zip(group, counts, strict=True):
            # Read the books after the chain, so a transaction sent meanwhile is included
            async with async_session() as session:
                signed = await session.scalar(
                    select(AgentWallet.next_nonce).where(AgentWallet.address == address)
                )
            if signed is not None and int(count, 16) > signed:
                await freeze_for_leaked_key(address)


async def check_once(rpc_url: str, network: str) -> None:
    errors = []
    for check, args in (
        (check_transactions, (rpc_url,)),
        (watch_transfers, (rpc_url, network)),
    ):
        try:
            await check(*args)
        except Exception as e:
            errors.append(str(e) or repr(e))
    if errors and state["error"] is None:
        logger.error(
            "Spending outside PayGuard is not being checked: %s. If this stays, set "
            "PAYMENT_RPC_URL to a node that allows eth_getLogs",
            "; ".join(dict.fromkeys(errors)),
        )
    state["error"] = "; ".join(dict.fromkeys(errors)) or None
    if not errors:
        state["last_success"] = datetime.now(timezone.utc).isoformat()


async def _loop(rpc_url: str, network: str) -> None:
    while True:
        await asyncio.sleep(reconcile.INTERVAL)
        await check_once(rpc_url, network)


async def run_scheduled(rpc_url: str | None, network: str) -> dict:
    """One round of all background checks, for servers that cannot run them by themselves."""
    if not rpc_url:
        return {**state, "error": "PAYMENT_RPC_URL is not set"}
    try:
        await reconcile.reconcile(rpc_url)
    except Exception as e:
        logger.warning("Could not check pending payments, will retry: %r", e)
    if network in chain.USDC:
        await check_once(rpc_url, network)
    # Another server may answer the dashboard, so the result goes to the database
    result = {
        "at": datetime.now(timezone.utc).isoformat(),
        "error": (state["error"] or "")[:100] or None,
    }
    async with async_session() as session:
        await session.merge(Setting(key="watcher", value=json.dumps(result)[:200]))
        if not result["error"]:
            await session.merge(Setting(key="watcher_success", value=result["at"]))
        await session.commit()
    return result


async def current_state() -> dict:
    if not SERVERLESS:
        return state
    async with async_session() as session:
        last = await session.get(Setting, "watcher")
        success = await session.get(Setting, "watcher_success")
    if last is None:
        return {"running": False, "last_success": None, "error": None}
    result = json.loads(last.value)
    age = datetime.now(timezone.utc) - datetime.fromisoformat(result["at"])
    return {
        "running": age < timedelta(minutes=5),  # otherwise the schedule has stopped
        "last_success": success and success.value,
        "error": result["error"],
    }


@asynccontextmanager
async def watching(network: str, rpc_url: str | None):
    if SERVERLESS or not rpc_url or network not in chain.USDC:
        yield
        return
    state.update(running=True, last_success=None, error=None)
    task = asyncio.create_task(_loop(rpc_url, network))
    try:
        yield
    finally:
        state["running"] = False
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
