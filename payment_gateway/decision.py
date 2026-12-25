"""One way to decide on a payment and book it, for every place where money can leave."""

from sqlalchemy import select

from db.database import async_session
from db.models import COUNTED_STATUSES, Approval, Transaction
from engine.rules import DEFAULT_POLICIES, PolicyEngine
from payment_gateway.receipts import add_receipt

HELD = "Waiting for a person to approve it"
APPROVAL_HOURS = 1  # then the agent has to ask again

# The endpoint list belongs to PayGuard's own API. Other payments have recipient lists.
OUTGOING_POLICY = PolicyEngine([r for r in DEFAULT_POLICIES if r.check != "approved_endpoints"])


async def find_counted(pid: str) -> Transaction | None:
    async with async_session() as session:
        result = await session.execute(
            select(Transaction)
            .where(Transaction.tx_hash == pid, Transaction.status.in_(COUNTED_STATUSES))
            .limit(1)
        )
        return result.scalars().first()


async def decide_and_record(
    orchestrator, tx_data: dict, pid: str, policy=None, violations=(), rows=(), hold=None
) -> str | None:
    """Evaluate a payment, store it, and sign a receipt for the decision.

    Call it while holding sender_lock(sender), or parallel payments can exceed a cap.
    `violations` were found by the caller; `rows` are saved together with an approved payment.
    With `hold`, a payment that would pass waits for a person instead. Where a person decides,
    an unusual pattern alone does not block; the rules still do.
    Returns the reason for a denial, HELD, or None if approved.
    """
    policy = policy or orchestrator.policy_engine
    evaluation = await orchestrator.evaluate_transaction(tx_data, policy, violations)
    used = [r for r in rows if isinstance(r, Approval)]
    if (hold or used) and evaluation["policy"]["decision"] != "block":
        evaluation["final_decision"] = "review"
    blocked = evaluation["final_decision"] == "block"
    held = hold is not None and not blocked
    decision, reason = evaluation["policy"]["decision"], evaluation["policy"]["reason"]
    if blocked:
        if decision != "block":
            reason = f"Anomaly detection: {', '.join(evaluation['anomaly']['flags'])}"
        decision = "block"
    elif held:
        decision, reason = "hold", HELD
    elif used:
        reason = f"{reason}; approved by a person ({used[0].id})"

    async with async_session() as session:
        tx = Transaction(
            **tx_data,
            status="blocked" if blocked else "held" if held else "pending",
            tx_hash=pid,
            policy_decision=decision,
            policy_reason=reason,
            anomaly_score=evaluation["anomaly"]["score"],
            flagged=0 if evaluation["final_decision"] == "allow" and not held else 1,
        )
        session.add(tx)
        await session.flush()  # gives it an ID
        await add_receipt(session, tx, evaluation, policy)
        if held:
            session.add(hold)
        elif not blocked:
            for row in rows:
                await session.merge(row)
        await session.commit()
    if held:
        return HELD
    return reason if blocked else None
