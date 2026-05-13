"""
Backtesting Engine.

Replays historical data through the AI decision pipeline with simulated
execution, slippage, and commissions. Produces full performance analytics.
"""
from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog

from core.models import Action, Bar, Side, Timeframe, TradeSignal

logger = structlog.get_logger(__name__)


@dataclass
class BacktestConfig:
    """Configuration for a backtest run."""

    symbols: list[str]
    start_date: datetime
    end_date: datetime
    initial_capital: float = 100_000.0
    commission_per_trade: float = 1.0       # flat $ per trade
    slippage_bps: float = 5.0               # basis points
    max_position_pct: float = 0.05          # 5% per position
    max_positions: int = 5
    timeframe: Timeframe = Timeframe.M5


@dataclass
class SimulatedFill:
    """A simulated order fill."""

    symbol: str
    side: Side
    qty: int
    price: float
    slippage: float
    commission: float
    timestamp: datetime


@dataclass
class SimulatedPosition:
    symbol: str
    side: Side
    qty: int
    entry_price: float
    entry_time: datetime
    stop_loss: float = 0.0
    take_profit: float = 0.0


@dataclass
class BacktestResult:
    """Full backtest performance report."""

    config: BacktestConfig
    trades: list[dict[str, Any]]
    equity_curve: list[dict[str, Any]]
    total_return_pct: float = 0.0
    sharpe_ratio: float = 0.0
    sortino_ratio: float = 0.0
    max_drawdown_pct: float = 0.0
    win_rate: float = 0.0
    profit_factor: float = 0.0
    expectancy: float = 0.0
    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    avg_win: float = 0.0
    avg_loss: float = 0.0
    max_consecutive_losses: int = 0
    avg_holding_period_minutes: float = 0.0


class SlippageModel:
    """Simulates realistic execution slippage."""

    @staticmethod
    def apply(price: float, side: Side, slippage_bps: float) -> float:
        slip = price * slippage_bps / 10_000
        if side == Side.BUY:
            return price + slip  # buying higher
        return price - slip  # selling lower


class BacktestEngine:
    """
    Event-driven backtester.

    Flow:
    1. Load historical bars
    2. Step through time, building indicator context
    3. Call decision function for each bar
    4. Simulate fills with slippage + commission
    5. Track positions, PnL, equity
    6. Compute performance metrics
    """

    def __init__(
        self,
        config: BacktestConfig,
        decision_fn: Any = None,  # async callable(symbol, bars, positions) -> TradeSignal | None
    ) -> None:
        self._config = config
        self._decision_fn = decision_fn
        self._cash = config.initial_capital
        self._positions: dict[str, SimulatedPosition] = {}
        self._trades: list[dict[str, Any]] = []
        self._equity_curve: list[dict[str, Any]] = []
        self._last_prices: dict[str, float] = {}

    async def run(self, historical_bars: dict[str, list[Bar]]) -> BacktestResult:
        """
        Execute the backtest over historical data.

        Args:
            historical_bars: {symbol: [Bar, ...]} sorted by timestamp ascending
        """
        logger.info(
            "backtest.start",
            symbols=self._config.symbols,
            start=str(self._config.start_date),
            end=str(self._config.end_date),
        )

        # Merge all bars into a single timeline
        timeline = self._build_timeline(historical_bars)

        for step in timeline:
            symbol = step["symbol"]
            bar = step["bar"]
            bars_so_far = step["history"]

            # Track current bar price to avoid look-ahead bias in equity calc
            self._last_prices[symbol] = bar.close

            # Check stop/target hits on open positions
            self._check_exits(symbol, bar)

            # Get AI decision (if callback provided)
            if self._decision_fn and len(bars_so_far) >= 20:
                try:
                    signal = await self._decision_fn(
                        symbol, bars_so_far, list(self._positions.values())
                    )
                    if signal:
                        self._process_signal(signal, bar)
                except Exception:
                    logger.exception("backtest.decision_error", symbol=symbol)

            # Record equity using only prices seen so far (no look-ahead)
            equity = self._compute_equity()
            self._equity_curve.append({
                "timestamp": bar.timestamp.isoformat(),
                "equity": round(equity, 2),
                "cash": round(self._cash, 2),
                "positions": len(self._positions),
            })

        # Close any remaining positions at last known prices
        self._close_all(historical_bars)

        return self._compute_metrics()

    def _build_timeline(
        self, historical_bars: dict[str, list[Bar]]
    ) -> list[dict[str, Any]]:
        """Merge bars into chronological timeline with running history."""
        events = []
        history: dict[str, list[Bar]] = {s: [] for s in historical_bars}

        for symbol, bars in historical_bars.items():
            for bar in bars:
                history[symbol] = history.get(symbol, [])
                events.append({
                    "symbol": symbol,
                    "bar": bar,
                    "history": list(history.get(symbol, [])),
                    "ts": bar.timestamp,
                })
                history[symbol].append(bar)

        events.sort(key=lambda e: e["ts"])
        return events

    def _check_exits(self, symbol: str, bar: Bar) -> None:
        """Check if any stop loss or take profit is hit."""
        pos = self._positions.get(symbol)
        if pos is None:
            return

        if pos.side == Side.BUY:
            if pos.stop_loss and bar.low <= pos.stop_loss:
                self._close_position(symbol, pos.stop_loss, bar.timestamp, "stop_loss")
            elif pos.take_profit and bar.high >= pos.take_profit:
                self._close_position(symbol, pos.take_profit, bar.timestamp, "take_profit")
        else:
            if pos.stop_loss and bar.high >= pos.stop_loss:
                self._close_position(symbol, pos.stop_loss, bar.timestamp, "stop_loss")
            elif pos.take_profit and bar.low <= pos.take_profit:
                self._close_position(symbol, pos.take_profit, bar.timestamp, "take_profit")

    def _process_signal(self, signal: TradeSignal, bar: Bar) -> None:
        """Process an AI signal in the simulation."""
        if signal.action == Action.HOLD:
            return

        if signal.action == Action.EXIT:
            if signal.symbol in self._positions:
                self._close_position(signal.symbol, bar.close, bar.timestamp, "ai_exit")
            return

        if signal.action in (Action.BUY, Action.SELL):
            # Don't double up
            if signal.symbol in self._positions:
                return
            if len(self._positions) >= self._config.max_positions:
                return
            # Only support long entries in the backtest to keep accounting simple
            if signal.action == Action.SELL:
                return

            side = Side.BUY
            price = SlippageModel.apply(bar.close, side, self._config.slippage_bps)

            # Position sizing
            risk_per_share = abs(price - signal.stop_loss) if signal.stop_loss else price * 0.02
            max_risk = self._cash * self._config.max_position_pct
            qty = max(1, int(max_risk / risk_per_share))
            cost = qty * price + self._config.commission_per_trade

            if cost > self._cash:
                qty = max(1, int((self._cash - self._config.commission_per_trade) / price))
                cost = qty * price + self._config.commission_per_trade

            if cost > self._cash or qty < 1:
                return

            self._cash -= cost
            self._positions[signal.symbol] = SimulatedPosition(
                symbol=signal.symbol,
                side=side,
                qty=qty,
                entry_price=price,
                entry_time=bar.timestamp,
                stop_loss=signal.stop_loss,
                take_profit=signal.take_profit,
            )

    def _close_position(
        self, symbol: str, exit_price: float, ts: datetime, reason: str
    ) -> None:
        """Close a position and record the trade."""
        pos = self._positions.pop(symbol, None)
        if pos is None:
            return

        fill_price = SlippageModel.apply(
            exit_price,
            Side.SELL if pos.side == Side.BUY else Side.BUY,
            self._config.slippage_bps,
        )

        if pos.side == Side.BUY:
            pnl = (fill_price - pos.entry_price) * pos.qty
        else:
            pnl = (pos.entry_price - fill_price) * pos.qty

        pnl -= self._config.commission_per_trade  # exit commission
        # Add only exit proceeds minus commission; entry cost was already debited
        self._cash += pos.qty * fill_price - self._config.commission_per_trade

        holding_mins = (ts - pos.entry_time).total_seconds() / 60

        self._trades.append({
            "symbol": symbol,
            "side": pos.side.value,
            "qty": pos.qty,
            "entry_price": round(pos.entry_price, 4),
            "exit_price": round(fill_price, 4),
            "pnl": round(pnl, 2),
            "pnl_pct": round(pnl / (pos.entry_price * pos.qty) * 100, 2),
            "entry_time": pos.entry_time.isoformat(),
            "exit_time": ts.isoformat(),
            "holding_minutes": round(holding_mins, 1),
            "exit_reason": reason,
        })

    def _close_all(self, historical_bars: dict[str, list[Bar]]) -> None:
        """Close remaining positions at last bar price."""
        for symbol in list(self._positions.keys()):
            bars = historical_bars.get(symbol, [])
            if bars:
                last_bar = bars[-1]
                self._last_prices[symbol] = last_bar.close
                self._close_position(
                    symbol, last_bar.close, last_bar.timestamp, "backtest_end"
                )

    def _compute_equity(self) -> float:
        """Compute total equity using only prices seen so far (no look-ahead)."""
        equity = self._cash
        for symbol, pos in self._positions.items():
            last_price = self._last_prices.get(symbol, pos.entry_price)
            equity += pos.qty * last_price
        return equity

    def _compute_metrics(self) -> BacktestResult:
        """Compute full performance analytics."""
        if not self._trades:
            return BacktestResult(
                config=self._config,
                trades=[],
                equity_curve=self._equity_curve,
            )

        pnls = [t["pnl"] for t in self._trades]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p <= 0]

        # Equity curve analysis
        equities = [e["equity"] for e in self._equity_curve]
        peak = equities[0] if equities else self._config.initial_capital
        max_dd = 0.0
        for eq in equities:
            peak = max(peak, eq)
            dd = (peak - eq) / peak * 100
            max_dd = max(max_dd, dd)

        # Returns for Sharpe/Sortino
        daily_returns = []
        if len(equities) > 1:
            for i in range(1, len(equities)):
                r = (equities[i] - equities[i - 1]) / equities[i - 1]
                daily_returns.append(r)

        sharpe = self._sharpe(daily_returns)
        sortino = self._sortino(daily_returns)

        # Consecutive losses
        max_consec_loss = 0
        current_streak = 0
        for p in pnls:
            if p <= 0:
                current_streak += 1
                max_consec_loss = max(max_consec_loss, current_streak)
            else:
                current_streak = 0

        # Profit factor
        gross_profit = sum(wins) if wins else 0
        gross_loss = abs(sum(losses)) if losses else 1
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else 0

        final_equity = equities[-1] if equities else self._config.initial_capital

        return BacktestResult(
            config=self._config,
            trades=self._trades,
            equity_curve=self._equity_curve,
            total_return_pct=round(
                (final_equity - self._config.initial_capital)
                / self._config.initial_capital
                * 100,
                2,
            ),
            sharpe_ratio=round(sharpe, 2),
            sortino_ratio=round(sortino, 2),
            max_drawdown_pct=round(max_dd, 2),
            win_rate=round(len(wins) / len(pnls) * 100, 1) if pnls else 0,
            profit_factor=round(profit_factor, 2),
            expectancy=round(sum(pnls) / len(pnls), 2),
            total_trades=len(pnls),
            winning_trades=len(wins),
            losing_trades=len(losses),
            avg_win=round(sum(wins) / len(wins), 2) if wins else 0,
            avg_loss=round(sum(losses) / len(losses), 2) if losses else 0,
            max_consecutive_losses=max_consec_loss,
            avg_holding_period_minutes=round(
                sum(t["holding_minutes"] for t in self._trades) / len(self._trades), 1
            ),
        )

    @staticmethod
    def _sharpe(returns: list[float], risk_free: float = 0.0, annualise: float = 252) -> float:
        if len(returns) < 2:
            return 0.0
        mean = sum(returns) / len(returns)
        std = (sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)) ** 0.5
        if std == 0:
            return 0.0
        return (mean - risk_free / annualise) / std * math.sqrt(annualise)

    @staticmethod
    def _sortino(returns: list[float], risk_free: float = 0.0, annualise: float = 252) -> float:
        if len(returns) < 2:
            return 0.0
        mean = sum(returns) / len(returns)
        downside = [r for r in returns if r < 0]
        if not downside:
            return 0.0
        down_std = (sum(r ** 2 for r in downside) / len(downside)) ** 0.5
        if down_std == 0:
            return 0.0
        return (mean - risk_free / annualise) / down_std * math.sqrt(annualise)
