"""
Example Strategy: VWAP Reclaim Momentum

This strategy detects when price reclaims VWAP with increasing volume,
signalling intraday momentum continuation. It's a bread-and-butter
day-trading setup suitable for liquid large-cap equities and ETFs.

Usage:
    This module is designed to be plugged into the AI Decision Engine
    as a pre-filter or as a standalone strategy for backtesting.

    from strategies.vwap_reclaim import VWAPReclaimStrategy
    strategy = VWAPReclaimStrategy()
    signal = strategy.evaluate(snapshot, indicators)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from core.models import Action, Bar, MarketRegime, TradeSignal, Timeframe
from indicators.engine import IndicatorSet
from uuid import uuid4


@dataclass
class VWAPReclaimConfig:
    """Tuneable parameters for the VWAP Reclaim strategy."""
    # Minimum relative volume vs 20-day average (1.5 = 150%)
    min_relative_volume: float = 1.3
    # RSI boundaries — avoid overbought entries
    rsi_floor: float = 35.0
    rsi_ceiling: float = 68.0
    # ATR multiplier for stop-loss distance
    atr_stop_multiplier: float = 1.5
    # ATR multiplier for take-profit distance
    atr_tp_multiplier: float = 3.0
    # Minimum R:R to generate a signal
    min_risk_reward: float = 1.8
    # Price must be within this % of VWAP to count as "reclaim"
    vwap_proximity_pct: float = 0.3
    # Minimum confidence score to emit a signal
    min_confidence: int = 60
    # Favorable regimes for this strategy
    favorable_regimes: list[MarketRegime] = field(default_factory=lambda: [
        MarketRegime.TRENDING_UP,
        MarketRegime.LOW_VOLATILITY,
    ])


class VWAPReclaimStrategy:
    """
    Detect VWAP reclaim setups in intraday data.

    Entry criteria:
        1. Price crossed above VWAP within the last few bars
        2. Relative volume is elevated (confirms institutional interest)
        3. RSI is not overbought (room to run)
        4. EMA alignment: EMA-9 > EMA-20 (short-term momentum positive)
        5. ATR-based stop gives acceptable R:R

    Exit criteria:
        - Hard stop at entry - (ATR × multiplier)
        - Take profit at entry + (ATR × multiplier)
        - Trailing stop after 1.5R in profit (handled by execution engine)
    """

    def __init__(self, config: VWAPReclaimConfig | None = None):
        self.config = config or VWAPReclaimConfig()

    def evaluate(
        self,
        symbol: str,
        bars: list[Bar],
        indicators: IndicatorSet,
        regime: MarketRegime = MarketRegime.UNKNOWN,
    ) -> Optional[TradeSignal]:
        """
        Evaluate bars + indicators and return a TradeSignal or None.
        """
        cfg = self.config

        if not bars or len(bars) < 5:
            return None

        current = bars[-1]
        prev = bars[-2]
        price = current.close

        # ── Check 1: VWAP proximity / reclaim ──
        if indicators.vwap is None:
            return None

        vwap = indicators.vwap
        vwap_dist_pct = abs(price - vwap) / vwap * 100

        # Price must be near or just above VWAP
        above_vwap = price > vwap
        near_vwap = vwap_dist_pct <= cfg.vwap_proximity_pct

        # Did we just cross above? (prev close was below or at VWAP)
        just_reclaimed = prev.close <= vwap and price > vwap

        if not (above_vwap or near_vwap):
            return None

        # ── Check 2: Volume confirmation ──
        rel_vol = indicators.relative_volume
        if rel_vol is None or rel_vol < cfg.min_relative_volume:
            return None

        # ── Check 3: RSI filter ──
        rsi = indicators.rsi_14
        if rsi is None or rsi < cfg.rsi_floor or rsi > cfg.rsi_ceiling:
            return None

        # ── Check 4: EMA alignment ──
        ema9 = indicators.ema_9
        ema20 = indicators.ema_21
        if ema9 is None or ema20 is None or ema9 <= ema20:
            return None

        # ── Check 5: ATR-based risk/reward ──
        atr = indicators.atr_14
        if atr is None or atr <= 0:
            return None

        stop_loss = round(price - atr * cfg.atr_stop_multiplier, 2)
        take_profit = round(price + atr * cfg.atr_tp_multiplier, 2)
        risk = price - stop_loss
        reward = take_profit - price

        if risk <= 0:
            return None

        rr = round(reward / risk, 2)
        if rr < cfg.min_risk_reward:
            return None

        # ── Confidence scoring ──
        score = 50  # base

        # VWAP reclaim freshness
        if just_reclaimed:
            score += 15
        elif above_vwap and near_vwap:
            score += 8

        # Volume strength (up to +15)
        score += min(15, int((rel_vol - 1.0) * 15))

        # RSI sweet-spot bonus (45-60 is ideal momentum zone)
        if 45 <= rsi <= 60:
            score += 10
        elif 40 <= rsi <= 65:
            score += 5

        # Regime bonus
        if regime in cfg.favorable_regimes:
            score += 10

        # R:R bonus
        if rr >= 3.0:
            score += 5

        score = min(99, max(1, score))

        if score < cfg.min_confidence:
            return None

        # ── Build reasoning ──
        reasoning = []
        if just_reclaimed:
            reasoning.append("Fresh VWAP reclaim")
        else:
            reasoning.append(f"Trading above VWAP ({vwap_dist_pct:.1f}% proximity)")

        reasoning.append(f"Relative volume {rel_vol:.1f}x (elevated)")
        reasoning.append(f"RSI {rsi:.0f} — room to run")
        reasoning.append(f"EMA-9 > EMA-21 — short-term momentum positive")
        reasoning.append(f"R:R {rr:.1f}:1")

        if regime in cfg.favorable_regimes:
            reasoning.append(f"Favorable regime: {regime.value}")

        return TradeSignal(
            id=uuid4(),
            symbol=symbol,
            action=Action.BUY,
            confidence=score,
            entry=round(price, 2),
            stop_loss=stop_loss,
            take_profit=take_profit,
            risk_reward=rr,
            reasoning=reasoning,
            metadata={"strategy": "vwap_reclaim", "atr": atr, "vwap": vwap},
        )


class ORBStrategy:
    """
    Opening Range Breakout strategy.

    After the first 15-minute candle, trade breakouts of the high/low
    with volume confirmation. Classic day-trading approach for gap-and-go
    or range-expansion mornings.
    """

    def __init__(
        self,
        orb_minutes: int = 15,
        min_relative_volume: float = 1.5,
        atr_stop_mult: float = 1.0,
        atr_tp_mult: float = 2.5,
    ):
        self.orb_minutes = orb_minutes
        self.min_relative_volume = min_relative_volume
        self.atr_stop_mult = atr_stop_mult
        self.atr_tp_mult = atr_tp_mult

    def evaluate(
        self,
        symbol: str,
        bars_1m: list[Bar],
        indicators: IndicatorSet,
        regime: MarketRegime = MarketRegime.UNKNOWN,
    ) -> Optional[TradeSignal]:
        """
        Evaluate 1-minute bars for an ORB breakout.
        Requires at least orb_minutes + 1 bars after market open.
        """
        if len(bars_1m) < self.orb_minutes + 2:
            return None

        # Compute opening range from first N bars
        orb_bars = bars_1m[:self.orb_minutes]
        orb_high = max(b.high for b in orb_bars)
        orb_low = min(b.low for b in orb_bars)
        orb_range = orb_high - orb_low

        if orb_range <= 0:
            return None

        current = bars_1m[-1]
        prev = bars_1m[-2]
        price = current.close

        # Check volume
        rel_vol = indicators.relative_volume
        if rel_vol is None or rel_vol < self.min_relative_volume:
            return None

        atr = indicators.atr_14
        if atr is None or atr <= 0:
            return None

        # Bullish breakout
        if price > orb_high and prev.close <= orb_high:
            stop_loss = round(orb_high - atr * self.atr_stop_mult, 2)
            take_profit = round(price + atr * self.atr_tp_mult, 2)
            risk = price - stop_loss
            if risk <= 0:
                return None
            rr = round((take_profit - price) / risk, 2)

            confidence = 65
            if rel_vol > 2.0:
                confidence += 10
            if regime == MarketRegime.TRENDING_UP:
                confidence += 10

            return TradeSignal(
                id=uuid4(),
                symbol=symbol,
                action=Action.BUY,
                confidence=min(95, confidence),
                entry=round(price, 2),
                stop_loss=stop_loss,
                take_profit=take_profit,
                risk_reward=rr,
                reasoning=[
                    f"ORB bullish breakout above {orb_high:.2f}",
                    f"Opening range: {orb_range:.2f}",
                    f"Relative volume {rel_vol:.1f}x",
                ],
                metadata={"strategy": "orb_breakout", "orb_high": orb_high, "orb_low": orb_low},
            )

        # Bearish breakdown
        if price < orb_low and prev.close >= orb_low:
            stop_loss = round(orb_low + atr * self.atr_stop_mult, 2)
            take_profit = round(price - atr * self.atr_tp_mult, 2)
            risk = stop_loss - price
            if risk <= 0:
                return None
            rr = round((price - take_profit) / risk, 2)

            confidence = 65
            if rel_vol > 2.0:
                confidence += 10
            if regime == MarketRegime.TRENDING_DOWN:
                confidence += 10

            return TradeSignal(
                id=uuid4(),
                symbol=symbol,
                action=Action.SELL,
                confidence=min(95, confidence),
                entry=round(price, 2),
                stop_loss=stop_loss,
                take_profit=take_profit,
                risk_reward=rr,
                reasoning=[
                    f"ORB bearish breakdown below {orb_low:.2f}",
                    f"Opening range: {orb_range:.2f}",
                    f"Relative volume {rel_vol:.1f}x",
                ],
                metadata={"strategy": "orb_breakdown", "orb_high": orb_high, "orb_low": orb_low},
            )

        return None
