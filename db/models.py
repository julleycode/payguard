from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    BigInteger,
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
)
from sqlalchemy.orm import DeclarativeBase

# Transactions that moved money or are about to. "blocked" and "failed" rows are kept
# for the audit trail but never count towards spend, velocity or baselines.
COUNTED_STATUSES = ("pending", "settled")


class UTCDateTime(TypeDecorator):
    """Stores naive UTC, always returns timezone-aware UTC."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None and value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=timezone.utc) if value is not None else None


class Base(DeclarativeBase):
    pass


class Transaction(Base):
    __tablename__ = "transactions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(UTCDateTime, default=lambda: datetime.now(timezone.utc), index=True)
    sender = Column(String(42), nullable=False, index=True)
    receiver = Column(String(42), nullable=False, index=True)
    amount_usd = Column(Float, nullable=False)
    endpoint = Column(String(256), nullable=False)
    method = Column(String(10), nullable=False, default="GET")
    status = Column(String(20), nullable=False, default="settled")
    tx_hash = Column(String(66), nullable=True, index=True)
    network = Column(String(50), nullable=False, default="eip155:84532")

    # PayGuard fields
    policy_decision = Column(String(20), nullable=True)  # allow / warn / block
    policy_reason = Column(Text, nullable=True)
    anomaly_score = Column(Float, nullable=True)
    flagged = Column(Integer, default=0)

    __table_args__ = (Index("ix_transactions_sender_timestamp", "sender", "timestamp"),)


class OpenSettlement(Base):
    """What is needed to look up a pending payment on chain (payment_gateway/reconcile.py)."""

    __tablename__ = "open_settlements"

    pid = Column(String(66), primary_key=True)
    payer = Column(String(42), nullable=False)
    nonce = Column(String(64), nullable=False)
    valid_before = Column(BigInteger, nullable=False)
    asset = Column(String(42), nullable=False)


class AgentWallet(Base):
    """A wallet only PayGuard can sign for (wallet/service.py)."""

    __tablename__ = "agent_wallets"

    address = Column(String(42), primary_key=True)
    encrypted_key = Column(Text, nullable=False)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    recipients = Column(JSON, nullable=False)  # lower-case addresses, or "*" for anyone
    contracts = Column(JSON, nullable=False)  # lower-case address -> "swap" or "pay"
    approve_above = Column(Float, nullable=True)  # dollars; larger payments wait for a person
    next_nonce = Column(Integer, nullable=False, default=0)
    created_at = Column(UTCDateTime, default=lambda: datetime.now(timezone.utc))


class OpenTransaction(Base):
    """A signed transaction that is not final yet. Kept so it can be sent again."""

    __tablename__ = "open_transactions"

    tx_hash = Column(String(66), primary_key=True)
    address = Column(String(42), nullable=False, index=True)
    nonce = Column(Integer, nullable=False)
    raw = Column(Text, nullable=False)


class WalletRequest(Base):
    """Remembers request IDs, so a repeated request is not paid twice."""

    __tablename__ = "wallet_requests"

    address = Column(String(42), primary_key=True)
    request_id = Column(String(64), primary_key=True)
    tx_hash = Column(String(66), nullable=False)


class Approval(Base):
    """A payment that waits for a person, or was approved by one (payment_gateway/decision.py)."""

    __tablename__ = "approvals"

    id = Column(String(20), primary_key=True)
    created_at = Column(UTCDateTime, nullable=False, index=True)
    address = Column(String(42), nullable=False, index=True)
    fingerprint = Column(String(64), nullable=False)  # what exactly was asked for
    action = Column(String(256), nullable=False)
    receiver = Column(String(42), nullable=False)
    amount_usd = Column(Float, nullable=False)
    status = Column(String(20), nullable=False)  # waiting / approved / denied / used


class DecisionReceipt(Base):
    """Signed proof of one decision, chained to the agent's previous one (receipts.py)."""

    __tablename__ = "decision_receipts"

    address = Column(String(42), primary_key=True)
    seq = Column(Integer, primary_key=True, autoincrement=False)
    transaction_id = Column(Integer, nullable=False, index=True)
    payment_id = Column(String(66), nullable=False, index=True)
    body = Column(Text, nullable=False)
    hash = Column(String(64), nullable=False)
    signature = Column(String(128), nullable=False)
    public_key = Column(String(64), nullable=False)


class PolicyVersion(Base):
    """The exact rules a receipt refers to."""

    __tablename__ = "policy_versions"

    version = Column(String(16), primary_key=True)
    body = Column(Text, nullable=False)


class Setting(Base):
    __tablename__ = "settings"

    key = Column(String(50), primary_key=True)
    value = Column(String(200), nullable=False)


class ChainCursor(Base):
    """Last block checked for payments outside PayGuard."""

    __tablename__ = "chain_cursors"

    network = Column(String(50), primary_key=True)
    block = Column(BigInteger, nullable=False)


class PolicyViolation(Base):
    __tablename__ = "policy_violations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(UTCDateTime, default=lambda: datetime.now(timezone.utc))
    transaction_id = Column(Integer, nullable=True)
    rule_name = Column(String(100), nullable=False)
    severity = Column(String(20), nullable=False)  # critical / warning / info
    description = Column(Text, nullable=False)
    agent_address = Column(String(42), nullable=False)


class AgentProfile(Base):
    __tablename__ = "agent_profiles"

    id = Column(Integer, primary_key=True, autoincrement=True)
    address = Column(String(42), nullable=False, unique=True, index=True)
    name = Column(String(100), nullable=False)
    daily_cap = Column(Float, default=100.0)
    max_per_tx = Column(Float, default=5.0)
    status = Column(String(20), default="active")  # active / frozen / suspended
    total_spent = Column(Float, default=0.0)
    total_transactions = Column(Integer, default=0)
    created_at = Column(UTCDateTime, default=lambda: datetime.now(timezone.utc))


class AuditReport(Base):
    __tablename__ = "audit_reports"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(UTCDateTime, default=lambda: datetime.now(timezone.utc))
    report_type = Column(String(50), nullable=False)
    agent_address = Column(String(42), nullable=True)
    period_start = Column(UTCDateTime, nullable=False)
    period_end = Column(UTCDateTime, nullable=False)
    flagged_count = Column(Integer, default=0)
    blocked_count = Column(Integer, default=0)
    total_transactions = Column(Integer, default=0)
    risk_level = Column(String(20), default="low")
    summary = Column(Text, nullable=False)
    recommendations = Column(Text, nullable=True)
    llm_analysis = Column(Text, nullable=True)
