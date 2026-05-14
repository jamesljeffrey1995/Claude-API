"""
Domain models shared across the entire system.
Strict Pydantic v2 schemas ensure data integrity at every boundary.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, field_validator


# ── Enums ────────────────────────────────────────────────────────────────────

class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class Action(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"
    EXIT = "EXIT"
    REDUCE = "REDUCE"


class OrderType(str, Enum):
    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"
    STOP_LIMIT = "stop_limit"
    TRAILING_STOP = "trailing_stop"


class OrderStatus(str, Enum):
    PENDING = "pending"
    SUBMITTED = "submitted"
    PARTIAL = "partial"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    FAILED = "failed"


class MarketRegime(str, Enum):
    TRENDING_UP = "trending_up"
    TRENDING_DOWN = "trending_down"
    RANGING = "ranging"
    HIGH_VOLATILITY = "high_volatility"
    LOW_VOLATILITY = "low_volatility"
    CRISIS = "crisis"
    UNKNOWN = "unknown"


class Timeframe(str, Enum):
    M1 = "1m"
    M5 = "5m"
    M15 = "15m"
    H1 = "1h"
    H4 = "4h"
    D1 = "1d"


# ── Market data ──────────────────────────────────────────────────────────────

class Bar(BaseModel):
    """Single OHLCV bar."""
    symbol: str
    timestamp: datetime
    timeframe: Timeframe
    open: float
    high: float
    low: float
    close: float
    volume: float
    vwap: float | None = None


class Quote(BaseModel):
    """Best bid/ask snapshot."""
    symbol: str
    timestamp: datetime
    bid: float
    ask: float
    bid_size: float
    ask_size: float

    @property
    def spread(self) -> float:
        return self.ask - self.bid

    @property
    def spread_pct(self) -> float:
        mid = (self.bid + self.ask) / 2
        return (self.spread / mid) * 100 if mid > 0 else 999.0


class MarketSnapshot(BaseModel):
    """Aggregated view of a single symbol at a point in time."""
    symbol: str
    timestamp: datetime
    bars: dict[Timeframe, list[Bar]] = Field(default_factory=dict)
    latest_quote: Quote | None = None
    indicators: dict[str, Any] = Field(default_factory=dict)
    regime: MarketRegime = MarketRegime.UNKNOWN
    relative_volume: float | None = None


# ── AI signals ───────────────────────────────────────────────────────────────

class TradeSignal(BaseModel):
    """Output from the AI decision engine. Strict JSON contract."""
    id: UUID = Field(default_factory=uuid4)
    timestamp: datetime = Field(default_factory=datetime.utcnow)
    symbol: str
    action: Action
    confidence: int = Field(ge=0, le=100)
    entry: float
    stop_loss: float
    take_profit: float
    risk_reward: float = Field(ge=0)
    reasoning: list[str] = []
    agent_source: str = "ai_decision_engine"
    metadata: dict[str, Any] = {}

    @field_validator("confidence")
    @classmethod
    def _clamp(cls, v: int) -> int:
        return max(0, min(100, v))


# ── Orders and positions ─────────────────────────────────────────────────────

class OrderRequest(BaseModel):
    """What we send to the broker."""
    signal_id: UUID
    symbol: str
    side: Side
    qty: float
    order_type: OrderType = OrderType.LIMIT
    limit_price: float | None = None
    stop_price: float | None = None
    time_in_force: str = "day"
    # Bracket legs
    take_profit_price: float | None = None
    stop_loss_price: float | None = None


class OrderResult(BaseModel):
    """What the broker gives back."""
    broker_order_id: str
    signal_id: UUID
    symbol: str
    side: Side
    qty: float
    filled_qty: float = 0.0
    avg_fill_price: float | None = None
    status: OrderStatus = OrderStatus.PENDING
    submitted_at: datetime = Field(default_factory=datetime.utcnow)
    filled_at: datetime | None = None
    commission: float = 0.0
    latency_ms: float | None = None


class Position(BaseModel):
    """Current open position."""
    symbol: str
    side: Side
    qty: float
    avg_entry: float
    current_price: float = 0.0
    unrealised_pnl: float = 0.0
    realised_pnl: float = 0.0
    opened_at: datetime = Field(default_factory=datetime.utcnow)
    signal_id: UUID | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    sector: str = "unknown"


# ── Risk ─────────────────────────────────────────────────────────────────────

class RiskCheckResult(BaseModel):
    """Outcome of the risk management gate."""
    approved: bool
    signal_id: UUID
    original_qty: float
    adjusted_qty: float
    reasons: list[str] = []
    checks_passed: dict[str, bool] = {}


# ── Performance ──────────────────────────────────────────────────────────────

class DailyPerformance(BaseModel):
    date: datetime
    starting_equity: float
    ending_equity: float
    realised_pnl: float
    unrealised_pnl: float
    total_trades: int
    winning_trades: int
    losing_trades: int
    max_drawdown_pct: float
    sharpe_ratio: float | None = None
