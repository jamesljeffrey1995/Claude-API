"""
Technical indicator calculations.

Pure functions operating on numpy arrays / pandas Series.
No side effects, no state — easy to test and backtest.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    from core.models import Bar


@dataclass(frozen=True)
class IndicatorSet:
    """Complete indicator snapshot for a symbol + timeframe."""
    symbol: str
    sma_20: float | None = None
    sma_50: float | None = None
    sma_200: float | None = None
    ema_9: float | None = None
    ema_21: float | None = None
    rsi_14: float | None = None
    macd: float | None = None
    macd_signal: float | None = None
    macd_histogram: float | None = None
    atr_14: float | None = None
    bb_upper: float | None = None
    bb_middle: float | None = None
    bb_lower: float | None = None
    vwap: float | None = None
    relative_volume: float | None = None
    momentum_10: float | None = None
    trend_strength: float | None = None  # ADX


def sma(data: pd.Series, period: int) -> pd.Series:
    return data.rolling(window=period, min_periods=period).mean()


def ema(data: pd.Series, period: int) -> pd.Series:
    return data.ewm(span=period, adjust=False).mean()


def rsi(data: pd.Series, period: int = 14) -> pd.Series:
    delta = data.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def macd(
    data: pd.Series,
    fast: int = 12,
    slow: int = 26,
    signal_period: int = 9,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    fast_ema = ema(data, fast)
    slow_ema = ema(data, slow)
    macd_line = fast_ema - slow_ema
    signal_line = ema(macd_line, signal_period)
    histogram = macd_line - signal_line
    return macd_line, signal_line, histogram


def atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    tr1 = high - low
    tr2 = (high - close.shift(1)).abs()
    tr3 = (low - close.shift(1)).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    return tr.rolling(window=period, min_periods=period).mean()


def bollinger_bands(
    data: pd.Series,
    period: int = 20,
    std_dev: float = 2.0,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    middle = sma(data, period)
    rolling_std = data.rolling(window=period, min_periods=period).std()
    upper = middle + (rolling_std * std_dev)
    lower = middle - (rolling_std * std_dev)
    return upper, middle, lower


def vwap(high: pd.Series, low: pd.Series, close: pd.Series, volume: pd.Series) -> pd.Series:
    typical_price = (high + low + close) / 3
    cum_tp_vol = (typical_price * volume).cumsum()
    cum_vol = volume.cumsum()
    return cum_tp_vol / cum_vol.replace(0, np.nan)


def relative_volume(volume: pd.Series, lookback: int = 20) -> pd.Series:
    avg_vol = volume.rolling(window=lookback, min_periods=lookback).mean()
    return volume / avg_vol.replace(0, np.nan)


def momentum(data: pd.Series, period: int = 10) -> pd.Series:
    return data.pct_change(periods=period) * 100


def adx(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    """Average Directional Index — trend strength (0-100)."""
    plus_dm = high.diff().clip(lower=0)
    minus_dm = (-low.diff()).clip(lower=0)
    # Zero out when the other DM is larger
    plus_dm[plus_dm < minus_dm] = 0
    minus_dm[minus_dm < plus_dm] = 0

    atr_vals = atr(high, low, close, period)
    plus_di = 100 * ema(plus_dm, period) / atr_vals.replace(0, np.nan)
    minus_di = 100 * ema(minus_dm, period) / atr_vals.replace(0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    return ema(dx, period)


class IndicatorEngine:
    """Stateless wrapper that computes indicators from a list of Bar objects."""

    def compute_all(self, bars: list[Bar]) -> IndicatorSet:
        """Convert a list of Bar objects to a DataFrame and compute all indicators."""
        if not bars:
            return IndicatorSet(symbol="")
        symbol = bars[0].symbol
        df = pd.DataFrame([
            {
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "volume": b.volume,
            }
            for b in bars
        ])
        return compute_all(df, symbol)

    def _sma(self, prices: list[float], period: int) -> float | None:
        val = sma(pd.Series(prices), period).iloc[-1]
        return float(val) if not pd.isna(val) else None

    def _ema(self, prices: list[float], period: int) -> float | None:
        val = ema(pd.Series(prices), period).iloc[-1]
        return float(val) if not pd.isna(val) else None

    def _rsi(self, prices: list[float], period: int) -> float | None:
        val = rsi(pd.Series(prices), period).iloc[-1]
        return float(val) if not pd.isna(val) else None


def compute_all(df: pd.DataFrame, symbol: str) -> IndicatorSet:
    """
    Compute all indicators from a DataFrame with columns:
    open, high, low, close, volume.

    Returns the *latest* values as an IndicatorSet.
    """
    c = df["close"]
    h = df["high"]
    l_ = df["low"]
    v = df["volume"]

    sma_20_s = sma(c, 20)
    sma_50_s = sma(c, 50)
    sma_200_s = sma(c, 200)
    ema_9_s = ema(c, 9)
    ema_21_s = ema(c, 21)
    rsi_s = rsi(c)
    macd_line, macd_sig, macd_hist = macd(c)
    atr_s = atr(h, l_, c)
    bb_up, bb_mid, bb_low = bollinger_bands(c)
    vwap_s = vwap(h, l_, c, v)
    rvol_s = relative_volume(v)
    mom_s = momentum(c)
    adx_s = adx(h, l_, c)

    def _last(series: pd.Series) -> float | None:
        val = series.iloc[-1] if len(series) > 0 else None
        return float(val) if val is not None and not pd.isna(val) else None

    return IndicatorSet(
        symbol=symbol,
        sma_20=_last(sma_20_s),
        sma_50=_last(sma_50_s),
        sma_200=_last(sma_200_s),
        ema_9=_last(ema_9_s),
        ema_21=_last(ema_21_s),
        rsi_14=_last(rsi_s),
        macd=_last(macd_line),
        macd_signal=_last(macd_sig),
        macd_histogram=_last(macd_hist),
        atr_14=_last(atr_s),
        bb_upper=_last(bb_up),
        bb_middle=_last(bb_mid),
        bb_lower=_last(bb_low),
        vwap=_last(vwap_s),
        relative_volume=_last(rvol_s),
        momentum_10=_last(mom_s),
        trend_strength=_last(adx_s),
    )
