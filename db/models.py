from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


class Transaction(Base):
    __tablename__ = "transactions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(DateTime, default=lambda: datetime.now(timezone.utc), index=True)
    sender = Column(String(42), nullable=False, index=True)
    receiver = Column(String(42), nullable=False, index=True)
    amount_usd = Column(Float, nullable=False)
    endpoint = Column(String(256), nullable=False)
    method = Column(String(10), nullable=False, default="GET")
    status = Column(String(20), nullable=False, default="settled")
    tx_hash = Column(String(66), nullable=True)
    network = Column(String(50), nullable=False, default="eip155:84532")

    # PayGuard fields
    policy_decision = Column(String(20), nullable=True)  # allow / warn / block
    policy_reason = Column(Text, nullable=True)
    anomaly_score = Column(Float, nullable=True)
    flagged = Column(Integer, default=0)


class PolicyViolation(Base):
    __tablename__ = "policy_violations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(DateTime, default=lambda: datetime.now(timezone.utc))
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
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class AuditReport(Base):
    __tablename__ = "audit_reports"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    report_type = Column(String(50), nullable=False)
    agent_address = Column(String(42), nullable=True)
    period_start = Column(DateTime, nullable=False)
    period_end = Column(DateTime, nullable=False)
    flagged_count = Column(Integer, default=0)
    blocked_count = Column(Integer, default=0)
    total_transactions = Column(Integer, default=0)
    risk_level = Column(String(20), default="low")
    summary = Column(Text, nullable=False)
    recommendations = Column(Text, nullable=True)
    llm_analysis = Column(Text, nullable=True)
