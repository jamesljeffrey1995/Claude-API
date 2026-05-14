"""
SQLAlchemy async engine, session factory, and ORM models.
"""
from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime

from sqlalchemy import (
    Boolean, Column, DateTime, Enum, Float, Integer, String, Text,
    UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.asyncio import (
    AsyncSession, async_sessionmaker, create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from config import get_settings


class Base(DeclarativeBase):
    pass


# ── ORM models ───────────────────────────────────────────────────────────────

class TradeRecord(Base):
    __tablename__ = "trades"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    signal_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    symbol = Column(String(20), nullable=False, index=True)
    side = Column(String(4), nullable=False)
    action = Column(String(10), nullable=False)
    qty = Column(Float, nullable=False)
    entry_price = Column(Float)
    exit_price = Column(Float)
    stop_loss = Column(Float)
    take_profit = Column(Float)
    confidence = Column(Integer)
    pnl = Column(Float, default=0.0)
    commission = Column(Float, default=0.0)
    status = Column(String(20), default="pending")
    reasoning = Column(JSONB, default=list)
    broker_order_id = Column(String(100))
    opened_at = Column(DateTime, default=func.now())
    closed_at = Column(DateTime)
    latency_ms = Column(Float)
    metadata_ = Column("metadata", JSONB, default=dict)


class SignalLog(Base):
    __tablename__ = "signal_log"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    timestamp = Column(DateTime, default=func.now(), index=True)
    symbol = Column(String(20), nullable=False)
    action = Column(String(10), nullable=False)
    confidence = Column(Integer)
    entry = Column(Float)
    stop_loss = Column(Float)
    take_profit = Column(Float)
    risk_reward = Column(Float)
    reasoning = Column(JSONB, default=list)
    risk_approved = Column(Boolean)
    risk_reasons = Column(JSONB, default=list)
    executed = Column(Boolean, default=False)
    raw_ai_response = Column(Text)


class DailyPerfRecord(Base):
    __tablename__ = "daily_performance"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    date = Column(DateTime, nullable=False, unique=True)
    starting_equity = Column(Float)
    ending_equity = Column(Float)
    realised_pnl = Column(Float)
    unrealised_pnl = Column(Float)
    total_trades = Column(Integer)
    winning_trades = Column(Integer)
    losing_trades = Column(Integer)
    max_drawdown_pct = Column(Float)
    sharpe_ratio = Column(Float)


class AgentMemory(Base):
    __tablename__ = "agent_memory"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_name = Column(String(50), nullable=False, index=True)
    memory_type = Column(String(30), nullable=False)  # trade_journal, regime, setup_win, setup_fail, daily_summary
    content = Column(JSONB, nullable=False)
    created_at = Column(DateTime, default=func.now())
    relevance_score = Column(Float, default=1.0)  # decays over time

    __table_args__ = (
        UniqueConstraint("agent_name", "memory_type", "created_at"),
    )


# ── Engine + session ─────────────────────────────────────────────────────────

_engine = None
_session_factory = None


def get_engine():
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = create_async_engine(
            settings.database_url,
            pool_size=settings.database_pool_size,
            pool_pre_ping=True,
            echo=False,
        )
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
        )
    return _session_factory


@asynccontextmanager
async def get_db():
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def init_db() -> None:
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def close_db() -> None:
    global _engine
    if _engine:
        await _engine.dispose()
        _engine = None
