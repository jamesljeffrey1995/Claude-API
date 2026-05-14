"""
Risk Management Engine — THE most important module.

Every trade signal passes through this deterministic gate before execution.
The AI can NEVER bypass these checks.

Design principle: fail-safe.  If in doubt, reject the trade.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta

import structlog

from config import get_settings
from core.models import (
    Action, Position, RiskCheckResult, Side, TradeSignal,
)

logger = structlog.get_logger(__name__)


class CircuitBreaker:
    """Tracks system-level conditions that halt all trading."""

    def __init__(self) -> None:
        self._settings = get_settings()
        self.is_tripped = False
        self.trip_reason: str = ""
        self.tripped_at: datetime | None = None
        self.consecutive_losses = 0
        self.daily_trade_count = 0
        self.daily_pnl = 0.0
        self.api_errors = 0
        self._last_reset_date: str = ""
        self._starting_equity: float = 0.0

    def reset_daily(self) -> None:
        today = datetime.utcnow().strftime("%Y-%m-%d")
        if today != self._last_reset_date:
            self.daily_trade_count = 0
            self.daily_pnl = 0.0
            self._starting_equity = 0.0
            self._last_reset_date = today
            # Don't auto-reset circuit breaker trips — require manual ack
            logger.info("circuit_breaker.daily_reset")

    def update_equity(self, equity: float) -> None:
        """Record baseline equity for drawdown calculation (call once per day)."""
        if self._starting_equity == 0.0 and equity > 0:
            self._starting_equity = equity

    def record_trade_result(self, pnl: float) -> None:
        self.daily_pnl += pnl
        self.daily_trade_count += 1
        if pnl < 0:
            self.consecutive_losses += 1
        else:
            self.consecutive_losses = 0
        self._check_conditions()

    def record_api_error(self) -> None:
        self.api_errors += 1
        self._check_conditions()

    def clear_api_errors(self) -> None:
        self.api_errors = 0

    def _check_conditions(self) -> None:
        s = self._settings
        if self.consecutive_losses >= s.max_consecutive_losses:
            self._trip(f"consecutive_losses={self.consecutive_losses}")
        if self.daily_trade_count >= s.max_daily_trades:
            self._trip(f"daily_trade_limit={self.daily_trade_count}")
        if self.api_errors >= s.api_error_threshold:
            self._trip(f"api_errors={self.api_errors}")
        if self._starting_equity > 0 and self.daily_pnl < 0:
            drawdown_pct = abs(self.daily_pnl) / self._starting_equity * 100
            if drawdown_pct >= s.max_daily_drawdown_pct:
                self._trip(f"daily_drawdown={drawdown_pct:.2f}%")

    def _trip(self, reason: str) -> None:
        if not self.is_tripped:
            self.is_tripped = True
            self.trip_reason = reason
            self.tripped_at = datetime.utcnow()
            logger.critical("circuit_breaker.TRIPPED", reason=reason)

    def manual_reset(self) -> None:
        """Explicit human action required to resume after a trip."""
        logger.warning("circuit_breaker.manual_reset", previous_reason=self.trip_reason)
        self.is_tripped = False
        self.trip_reason = ""
        self.tripped_at = None
        self.consecutive_losses = 0
        self.api_errors = 0


class RiskManager:
    """
    Deterministic risk gate.

    Takes a TradeSignal + current portfolio state and returns an approval
    decision with adjusted position size.  NEVER raises — always returns
    a RiskCheckResult.
    """

    def __init__(self) -> None:
        self._settings = get_settings()
        self.circuit_breaker = CircuitBreaker()

    def check(
        self,
        signal: TradeSignal,
        portfolio_equity: float,
        open_positions: list[Position],
        daily_pnl: float = 0.0,
    ) -> RiskCheckResult:
        """
        Run all risk checks. Returns approval/rejection with reasons.
        """
        checks: dict[str, bool] = {}
        reasons: list[str] = []
        s = self._settings

        # ── Circuit breaker ──────────────────────────────────
        self.circuit_breaker.reset_daily()
        self.circuit_breaker.update_equity(portfolio_equity)
        if self.circuit_breaker.is_tripped:
            return RiskCheckResult(
                approved=False,
                signal_id=signal.id,
                original_qty=0,
                adjusted_qty=0,
                reasons=[f"circuit_breaker_tripped: {self.circuit_breaker.trip_reason}"],
                checks_passed={"circuit_breaker": False},
            )
        checks["circuit_breaker"] = True

        # ── Confidence threshold ─────────────────────────────
        conf_ok = signal.confidence >= s.min_ai_confidence
        checks["confidence"] = conf_ok
        if not conf_ok:
            reasons.append(
                f"confidence {signal.confidence} < min {s.min_ai_confidence}"
            )

        # ── Exit/reduce signals always approved (never block position closing) ──
        if signal.action == Action.HOLD:
            return RiskCheckResult(
                approved=False,
                signal_id=signal.id,
                original_qty=0,
                adjusted_qty=0,
                reasons=reasons,
                checks_passed=checks,
            )
        if signal.action in (Action.EXIT, Action.REDUCE):
            return RiskCheckResult(
                approved=True,
                signal_id=signal.id,
                original_qty=0,
                adjusted_qty=0,
                reasons=[],
                checks_passed={**checks, "exit_bypass": True},
            )

        # ── Daily drawdown ───────────────────────────────────
        max_dd = portfolio_equity * (s.max_daily_drawdown_pct / 100)
        dd_ok = abs(daily_pnl) < max_dd if daily_pnl < 0 else True
        checks["daily_drawdown"] = dd_ok
        if not dd_ok:
            reasons.append(
                f"daily_pnl {daily_pnl:.2f} exceeds max drawdown {max_dd:.2f}"
            )

        # ── Max open positions ───────────────────────────────
        pos_ok = len(open_positions) < s.max_open_positions
        checks["max_positions"] = pos_ok
        if not pos_ok:
            reasons.append(f"open_positions {len(open_positions)} >= max {s.max_open_positions}")

        # ── Risk/reward ratio ────────────────────────────────
        rr_ok = signal.risk_reward >= 1.5
        checks["risk_reward"] = rr_ok
        if not rr_ok:
            reasons.append(f"risk_reward {signal.risk_reward:.2f} < 1.5")

        # ── Stop loss must be set ────────────────────────────
        sl_ok = signal.stop_loss > 0
        checks["stop_loss_set"] = sl_ok
        if not sl_ok:
            reasons.append("stop_loss not set")

        # ── Position sizing (risk-based) ─────────────────────
        position_qty = self._calculate_position_size(
            signal=signal,
            portfolio_equity=portfolio_equity,
        )
        size_ok = position_qty > 0
        checks["position_size"] = size_ok
        if not size_ok:
            reasons.append("calculated position size is 0")

        # ── Portfolio exposure (includes proposed trade) ─────
        existing_exposure = sum(p.qty * p.current_price for p in open_positions)
        proposed_notional = position_qty * signal.entry
        total_exposure = existing_exposure + proposed_notional
        exposure_pct = (total_exposure / portfolio_equity * 100) if portfolio_equity > 0 else 0
        exp_ok = exposure_pct < s.max_portfolio_exposure_pct
        checks["portfolio_exposure"] = exp_ok
        if not exp_ok:
            reasons.append(
                f"exposure {exposure_pct:.1f}% >= max {s.max_portfolio_exposure_pct}%"
            )

        # ── Sector concentration ─────────────────────────────
        # TODO: integrate sector lookup
        checks["sector_concentration"] = True

        # ── All checks must pass ─────────────────────────────
        approved = all(checks.values())

        result = RiskCheckResult(
            approved=approved,
            signal_id=signal.id,
            original_qty=position_qty,
            adjusted_qty=position_qty if approved else 0,
            reasons=reasons,
            checks_passed=checks,
        )

        logger.info(
            "risk_manager.check",
            symbol=signal.symbol,
            approved=approved,
            checks=checks,
            qty=position_qty,
        )
        return result

    def _calculate_position_size(
        self,
        signal: TradeSignal,
        portfolio_equity: float,
    ) -> float:
        """
        Risk-based position sizing.

        risk_amount = portfolio * max_risk_pct
        risk_per_share = abs(entry - stop_loss)
        qty = risk_amount / risk_per_share
        """
        s = self._settings
        risk_amount = portfolio_equity * (s.max_single_trade_risk_pct / 100)
        risk_per_share = abs(signal.entry - signal.stop_loss)

        if risk_per_share <= 0:
            return 0.0

        qty = risk_amount / risk_per_share

        # Apply confidence scaling — lower confidence = smaller size
        confidence_factor = signal.confidence / 100.0
        qty *= confidence_factor

        # Floor to whole shares for equities
        qty = max(0, int(qty))

        return float(qty)

    def dynamic_volatility_adjustment(
        self,
        base_qty: float,
        current_atr: float,
        baseline_atr: float,
    ) -> float:
        """Reduce size when volatility is elevated."""
        if current_atr <= 0 or baseline_atr <= 0:
            return base_qty
        ratio = baseline_atr / current_atr  # < 1 when vol is high
        adjusted = base_qty * min(ratio, 1.0)  # never increase, only decrease
        return max(1.0, adjusted)
