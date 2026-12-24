"""
Signed receipts: proof of who decided what, under which version of the rules.

Every decision gets a receipt. It names the exact policy in force, includes the hash of the
agent's previous receipt, and is signed. Changing, removing or reordering one breaks the chain,
and anyone with the public key can check that without access to PayGuard.

Not covered: cutting off the newest receipts. Keep the last hash elsewhere to notice that.
"""

import hashlib
import json
import os
from datetime import datetime, timezone

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import select, text

from db.models import AgentProfile, AgentWallet, DecisionReceipt, PolicyVersion

FIRST = "0" * 64


def _canonical(data) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def _signing_key() -> Ed25519PrivateKey:
    # Its own purpose-bound key, derived so there is no third secret to look after
    secret = os.getenv("WALLET_MASTER_KEY") or os.getenv("PAYGUARD_API_KEY") or "development"
    seed = HKDF(hashes.SHA256(), 32, None, b"payguard decision receipts").derive(secret.encode())
    return Ed25519PrivateKey.from_private_bytes(seed)


def public_key() -> str:
    raw = _signing_key().public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return raw.hex()


async def add_receipt(session, tx, evaluation: dict, engine) -> None:
    """Add to the session of the decision, so both are stored or neither. The caller holds
    sender_lock(tx.sender), which keeps the chain in order."""
    profile = await session.scalar(
        select(AgentProfile).where(AgentProfile.address == tx.sender).limit(1)
    )
    wallet = await session.get(AgentWallet, tx.sender)
    policy = _canonical(
        {
            "rules": [
                {"name": r.name, "check": r.check, "params": r.params, "action": r.action.value}
                for r in engine.rules
            ],
            "agent": profile
            and {k: getattr(profile, k) for k in ("status", "daily_cap", "max_per_tx")},
            "wallet": wallet
            and {
                "recipients": sorted(wallet.recipients),
                "contracts": wallet.contracts,
                "approve_above": wallet.approve_above,
            },
        }
    )
    version = hashlib.sha256(policy.encode()).hexdigest()[:16]
    # Two agents can be the first under the same rules at the same moment
    await session.execute(
        text(
            "INSERT INTO policy_versions (version, body) VALUES (:version, :body) "
            "ON CONFLICT DO NOTHING"
        ),
        {"version": version, "body": policy},
    )

    last = await session.scalar(
        select(DecisionReceipt)
        .where(DecisionReceipt.address == tx.sender)
        .order_by(DecisionReceipt.seq.desc())
        .limit(1)
    )
    body = _canonical(
        {
            "seq": last.seq + 1 if last else 1,
            "previous": last.hash if last else FIRST,
            "time": datetime.now(timezone.utc).isoformat(),
            "agent": tx.sender,
            "decision": tx.policy_decision,
            "reason": tx.policy_reason,
            "action": tx.endpoint,
            "receiver": tx.receiver,
            "amount_usd": tx.amount_usd,
            "payment_id": tx.tx_hash,
            "network": tx.network,
            "risk": evaluation["anomaly"]["score"],
            "policy": version,
        }
    )
    digest = hashlib.sha256(body.encode()).hexdigest()
    session.add(
        DecisionReceipt(
            address=tx.sender,
            seq=last.seq + 1 if last else 1,
            transaction_id=tx.id,
            payment_id=tx.tx_hash,
            body=body,
            hash=digest,
            signature=_signing_key().sign(bytes.fromhex(digest)).hex(),
            public_key=public_key(),
        )
    )


async def export(address: str) -> dict:
    from db.database import async_session

    async with async_session() as session:
        found = await session.scalars(
            select(DecisionReceipt)
            .where(DecisionReceipt.address == address)
            .order_by(DecisionReceipt.seq)
        )
        receipts = [
            {
                "transaction_id": r.transaction_id,
                "body": r.body,
                "hash": r.hash,
                "signature": r.signature,
                "public_key": r.public_key,
            }
            for r in found
        ]
        used = {json.loads(r["body"])["policy"] for r in receipts}
        policies = await session.scalars(
            select(PolicyVersion).where(PolicyVersion.version.in_(used))
        )
        return {
            "agent": address,
            "receipts": receipts,
            "policies": {p.version: p.body for p in policies},
        }


def verify(exported: dict, trusted_key: str | None = None) -> dict:
    """Check a chain. Needs nothing but the export and, ideally, the expected public key."""

    def broken(seq, why):
        return {"valid": False, "receipts": len(exported["receipts"]), "at": seq, "problem": why}

    previous, keys = FIRST, set()
    for seq, r in enumerate(exported["receipts"], 1):
        body = json.loads(r["body"])
        if hashlib.sha256(r["body"].encode()).hexdigest() != r["hash"]:
            return broken(seq, "The receipt was changed")
        if body["seq"] != seq or body["previous"] != previous:
            return broken(seq, "A receipt before this one is missing or was replaced")
        if body["agent"] != exported["agent"]:
            return broken(seq, "The receipt belongs to another agent")
        if trusted_key and r["public_key"] != trusted_key:
            return broken(seq, "Signed with another key")
        try:
            key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(r["public_key"]))
            key.verify(bytes.fromhex(r["signature"]), bytes.fromhex(r["hash"]))
        except (InvalidSignature, ValueError):
            return broken(seq, "The signature is wrong")
        policy = exported["policies"].get(body["policy"], "")
        if hashlib.sha256(policy.encode()).hexdigest()[:16] != body["policy"]:
            return broken(seq, "The policy it refers to was changed")
        previous = r["hash"]
        keys.add(r["public_key"])
    return {
        "valid": True,
        "receipts": len(exported["receipts"]),
        "last_hash": previous,
        "public_keys": sorted(keys),
    }
