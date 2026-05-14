"""
Test suite for core modules.

Run with: python -m pytest tests/ -v
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from core.models import (
    Action, Bar, MarketRegime, OrderType, Position, Side, Timeframe, TradeSignal,
)
from indicators.engine import IndicatorEngine
from risk.risk_manager import CircuitBreaker, RiskManager


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def make_bars(prices: list[float], volume: float = 1000) -> list[Bar]:
    """Create synthetic bars from a price series."""
    bars = []
    for i, p in enumerate(prices):
        bars.append(Bar(
            symbol="TEST",
            timeframe=Timeframe.M1,
            timestamp=datetime(2025, 1, 1, 9, 30, tzinfo=timezone.utc) + timedelta(minutes=i),
            open=p,
            high=p * 1.005,
            low=p * 0.995,
            close=p,
            volume=volume,
        ))
    return bars


def make_signal(
    action: Action = Action.BUY,
    confidence: int = 80,
    entry: float = 100.0,
    stop_loss: float = 98.0,
    take_profit: float = 104.0,
) -> TradeSignal:
    return TradeSignal(
        id=uuid4(),
        symbol="TEST",
        action=action,
        confidence=confidence,
        entry=entry,
        stop_loss=stop_loss,
        take_profit=take_profit,
        risk_reward=round((take_profit - entry) / (entry - stop_loss), 1),
        reasoning=["test signal"],
    )


# ---------------------------------------------------------------------------
# Indicator Engine Tests
# ---------------------------------------------------------------------------

class TestIndicatorEngine:
    def test_sma(self):
        engine = IndicatorEngine()
        prices = list(range(1, 21))  # 1..20
        result = engine._sma(prices, 5)
        # SMA of last 5: (16+17+18+19+20)/5 = 18
        assert result == 18.0

    def test_ema(self):
        engine = IndicatorEngine()
        prices = [float(x) for x in range(1, 21)]
        result = engine._ema(prices, 5)
        assert result is not None
        assert isinstance(result, float)

    def test_rsi_overbought(self):
        engine = IndicatorEngine()
        # Strong uptrend → RSI should be high
        prices = [100 + i * 2 for i in range(20)]
        result = engine._rsi(prices, 14)
        assert result > 70

    def test_rsi_oversold(self):
        engine = IndicatorEngine()
        # Strong downtrend → RSI should be low
        prices = [100 - i * 2 for i in range(20)]
        result = engine._rsi(prices, 14)
        assert result < 30

    def test_compute_all_returns_indicators(self):
        engine = IndicatorEngine()
        bars = make_bars([100 + i * 0.5 for i in range(50)])
        result = engine.compute_all(bars)
        assert result.rsi_14 is not None
        assert result.sma_20 is not None
        assert result.atr_14 is not None
        assert result.vwap is not None

    def test_compute_all_insufficient_data(self):
        engine = IndicatorEngine()
        bars = make_bars([100, 101, 102])
        result = engine.compute_all(bars)
        # Should still return something without crashing
        assert result is not None


# ---------------------------------------------------------------------------
# Risk Manager Tests
# ---------------------------------------------------------------------------

class TestCircuitBreaker:
    def test_not_tripped_initially(self):
        cb = CircuitBreaker()
        assert not cb.is_tripped

    def test_trips_on_consecutive_losses(self):
        cb = CircuitBreaker()
        max_losses = cb._settings.max_consecutive_losses
        for _ in range(max_losses):
            cb.record_trade_result(-1.0)
        assert cb.is_tripped

    def test_win_resets_loss_streak(self):
        cb = CircuitBreaker()
        max_losses = cb._settings.max_consecutive_losses
        # Record (max-1) losses, then a win, then one more loss — should not trip
        for _ in range(max_losses - 1):
            cb.record_trade_result(-1.0)
        cb.record_trade_result(1.0)  # win resets streak
        cb.record_trade_result(-1.0)
        assert not cb.is_tripped

    def test_manual_reset(self):
        cb = CircuitBreaker()
        cb._trip("test reason")
        assert cb.is_tripped
        cb.manual_reset()
        assert not cb.is_tripped

    def test_trips_on_daily_drawdown(self):
        cb = CircuitBreaker()
        cb.update_equity(100_000)
        cb.record_trade_result(-3500)  # -3.5% which exceeds 2% default
        assert cb.is_tripped


class TestRiskManager:
    def test_rejects_low_confidence(self):
        rm = RiskManager()
        signal = make_signal(confidence=40)
        result = rm.check(
            signal=signal,
            portfolio_equity=100_000,
            open_positions=[],
            daily_pnl=0,
        )
        assert not result.approved
        assert any("confidence" in r.lower() for r in result.reasons)

    def test_approves_valid_signal(self):
        rm = RiskManager()
        signal = make_signal(confidence=80)
        result = rm.check(
            signal=signal,
            portfolio_equity=100_000,
            open_positions=[],
            daily_pnl=0,
        )
        assert result.approved
        assert result.adjusted_qty > 0

    def test_rejects_when_circuit_tripped(self):
        rm = RiskManager()
        rm.circuit_breaker._trip("test")
        signal = make_signal(confidence=90)
        result = rm.check(
            signal=signal,
            portfolio_equity=100_000,
            open_positions=[],
            daily_pnl=0,
        )
        assert not result.approved

    def test_rejects_bad_risk_reward(self):
        rm = RiskManager()
        signal = make_signal(
            entry=100, stop_loss=99, take_profit=100.5,  # R:R = 0.5
        )
        signal.risk_reward = 0.5
        result = rm.check(
            signal=signal,
            portfolio_equity=100_000,
            open_positions=[],
            daily_pnl=0,
        )
        assert not result.approved

    def test_position_sizing_scales_with_confidence(self):
        rm = RiskManager()
        sig_low = make_signal(confidence=60)
        sig_high = make_signal(confidence=95)

        res_low = rm.check(sig_low, 100_000, [], 0)
        res_high = rm.check(sig_high, 100_000, [], 0)

        if res_low.approved and res_high.approved:
            assert res_high.adjusted_qty >= res_low.adjusted_qty


# ---------------------------------------------------------------------------
# Trade Signal Model Tests
# ---------------------------------------------------------------------------

class TestTradeSignal:
    def test_signal_creation(self):
        signal = make_signal()
        assert signal.action == Action.BUY
        assert signal.confidence == 80
        assert signal.symbol == "TEST"

    def test_signal_metadata(self):
        signal = make_signal()
        assert isinstance(signal.metadata, dict)


# ---------------------------------------------------------------------------
# Backtesting Smoke Test
# ---------------------------------------------------------------------------

class TestBacktestSmoke:
    @pytest.mark.asyncio
    async def test_backtest_no_signals(self):
        from backtesting.engine import BacktestConfig, BacktestEngine

        config = BacktestConfig(
            symbols=["TEST"],
            start_date=datetime(2025, 1, 1, tzinfo=timezone.utc),
            end_date=datetime(2025, 1, 31, tzinfo=timezone.utc),
        )
        engine = BacktestEngine(config, decision_fn=None)
        bars = make_bars([100 + i * 0.1 for i in range(100)])
        result = await engine.run({"TEST": bars})
        assert result.total_trades == 0
        assert result.total_return_pct == 0
