"""
AI Decision Engine — the core intelligence layer.

Uses Claude to analyse market snapshots and produce structured trade signals.
Key design decisions:
  - Claude is called periodically (not per-tick) to manage cost and latency
  - Prompts include full market context, indicators, and agent memory
  - Output is strict JSON validated by Pydantic
  - All API errors are handled gracefully — the system never crashes on an AI failure
"""
from __future__ import annotations

import json
import time
from typing import Any

import anthropic
import structlog

from config import get_settings
from core.models import Action, MarketRegime, MarketSnapshot, TradeSignal
from indicators.engine import IndicatorSet
from memory.agent_memory import MemoryStore

logger = structlog.get_logger(__name__)

SYSTEM_PROMPT = """\
You are an expert quantitative day trader operating autonomously.

ROLE: Analyse the provided market data, technical indicators, market regime, \
and recent trade history to decide whether to BUY, SELL, HOLD, EXIT, or REDUCE \
a position on the given symbol.

RULES:
- You MUST output valid JSON and nothing else.
- confidence is 0-100. Below {min_confidence} will be auto-rejected.
- stop_loss MUST be set for every BUY/SELL signal.
- risk_reward MUST be >= 1.5 for any new entry.
- Never chase extended moves. Prefer pullback entries.
- If uncertain, output action=HOLD with reasoning.
- Consider the current market regime when sizing conviction.
- Factor in relative volume — high RVOL confirms breakouts.
- If an existing position exists, prefer EXIT or REDUCE over new entries.

OUTPUT FORMAT (strict JSON, no markdown):
{{
  "symbol": "<TICKER>",
  "action": "BUY|SELL|HOLD|EXIT|REDUCE",
  "confidence": <0-100>,
  "entry": <float>,
  "stop_loss": <float>,
  "take_profit": <float>,
  "risk_reward": <float>,
  "reasoning": ["reason1", "reason2", ...]
}}
"""

USER_PROMPT_TEMPLATE = """\
## Symbol: {symbol}
## Timestamp: {timestamp}
## Market regime: {regime}

### Current price: {current_price}
### Bid: {bid} / Ask: {ask} / Spread: {spread_pct:.3f}%

### Technical indicators ({timeframe}):
{indicators_text}

### Recent bars (last 5):
{recent_bars}

### Existing positions:
{positions_text}

### Recent trade history (last 10):
{trade_history}

### Agent memory (relevant context):
{memory_context}

Analyse this data and output your trading decision as strict JSON.
"""


class AIDecisionEngine:
    """Wraps Claude API for trading decisions."""

    def __init__(self, memory_store: MemoryStore | None = None) -> None:
        self._settings = get_settings()
        self._client = anthropic.AsyncAnthropic(api_key=self._settings.anthropic_api_key)
        self._memory = memory_store
        self._consecutive_errors = 0

    async def analyse(
        self,
        snapshot: MarketSnapshot,
        indicators: IndicatorSet,
        positions: list[dict[str, Any]] | None = None,
        trade_history: list[dict[str, Any]] | None = None,
    ) -> TradeSignal | None:
        """
        Send market context to Claude and parse the response into a TradeSignal.
        Returns None on failure (never raises to callers).
        """
        try:
            prompt = self._build_prompt(snapshot, indicators, positions, trade_history)
            t0 = time.monotonic()

            response = await self._client.messages.create(
                model=self._settings.claude_model,
                max_tokens=self._settings.claude_max_tokens,
                system=SYSTEM_PROMPT.format(
                    min_confidence=self._settings.min_ai_confidence,
                ),
                messages=[{"role": "user", "content": prompt}],
            )

            latency_ms = (time.monotonic() - t0) * 1000
            raw_text = response.content[0].text.strip()

            logger.info(
                "ai_engine.response",
                symbol=snapshot.symbol,
                latency_ms=round(latency_ms, 1),
                tokens_in=response.usage.input_tokens,
                tokens_out=response.usage.output_tokens,
            )

            signal = self._parse_response(raw_text, snapshot.symbol)
            if signal:
                signal.metadata["latency_ms"] = latency_ms
                signal.metadata["raw_response"] = raw_text
                self._consecutive_errors = 0
            return signal

        except anthropic.APIError as e:
            self._consecutive_errors += 1
            logger.error("ai_engine.api_error", error=str(e), consecutive=self._consecutive_errors)
            return None
        except Exception as e:
            self._consecutive_errors += 1
            logger.exception("ai_engine.unexpected_error", error=str(e))
            return None

    def _build_prompt(
        self,
        snapshot: MarketSnapshot,
        indicators: IndicatorSet,
        positions: list[dict[str, Any]] | None,
        trade_history: list[dict[str, Any]] | None,
    ) -> str:
        # Format indicators as readable text
        ind_lines = []
        for field_name in [
            "sma_20", "sma_50", "sma_200", "ema_9", "ema_21",
            "rsi_14", "macd", "macd_signal", "macd_histogram",
            "atr_14", "bb_upper", "bb_middle", "bb_lower",
            "vwap", "relative_volume", "momentum_10", "trend_strength",
        ]:
            val = getattr(indicators, field_name, None)
            if val is not None:
                ind_lines.append(f"  {field_name}: {val:.4f}")
        indicators_text = "\n".join(ind_lines) or "  (insufficient data)"

        # Format recent bars
        bars_text = "  (no bar data)"
        from core.models import Timeframe
        if Timeframe.M5 in snapshot.bars and snapshot.bars[Timeframe.M5]:
            recent = snapshot.bars[Timeframe.M5][-5:]
            bars_text = "\n".join(
                f"  {b.timestamp.isoformat()} O={b.open:.2f} H={b.high:.2f} "
                f"L={b.low:.2f} C={b.close:.2f} V={b.volume:.0f}"
                for b in recent
            )

        # Format positions
        positions_text = "  None"
        if positions:
            positions_text = "\n".join(
                f"  {p['symbol']} {p['side']} qty={p['qty']} "
                f"entry={p['avg_entry']:.2f} pnl={p.get('unrealised_pnl', 0):.2f}"
                for p in positions
            )

        # Format trade history
        history_text = "  No recent trades"
        if trade_history:
            history_text = "\n".join(
                f"  {t['symbol']} {t['action']} conf={t.get('confidence', '?')} "
                f"pnl={t.get('pnl', 0):.2f}"
                for t in trade_history[-10:]
            )

        # Get agent memory context
        memory_text = "  No relevant memory"
        # (memory integration point — would query MemoryStore here)

        quote = snapshot.latest_quote
        return USER_PROMPT_TEMPLATE.format(
            symbol=snapshot.symbol,
            timestamp=snapshot.timestamp.isoformat(),
            regime=snapshot.regime.value,
            current_price=quote.ask if quote else "N/A",
            bid=quote.bid if quote else "N/A",
            ask=quote.ask if quote else "N/A",
            spread_pct=quote.spread_pct if quote else 0,
            timeframe="5m",
            indicators_text=indicators_text,
            recent_bars=bars_text,
            positions_text=positions_text,
            trade_history=history_text,
            memory_context=memory_text,
        )

    def _parse_response(self, raw: str, symbol: str) -> TradeSignal | None:
        """Parse Claude's JSON response into a validated TradeSignal."""
        # Strip markdown fences if Claude adds them despite instructions
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.endswith("```"):
            cleaned = cleaned.rsplit("```", 1)[0]
        cleaned = cleaned.strip()

        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError:
            logger.warning("ai_engine.json_parse_failed", raw=raw[:200])
            return None

        # Validate required fields
        required = {"symbol", "action", "confidence", "entry", "stop_loss", "take_profit"}
        if not required.issubset(data.keys()):
            missing = required - set(data.keys())
            logger.warning("ai_engine.missing_fields", missing=list(missing))
            return None

        try:
            signal = TradeSignal(
                symbol=data.get("symbol", symbol),
                action=Action(data["action"]),
                confidence=int(data["confidence"]),
                entry=float(data["entry"]),
                stop_loss=float(data["stop_loss"]),
                take_profit=float(data["take_profit"]),
                risk_reward=float(data.get("risk_reward", 0)),
                reasoning=data.get("reasoning", []),
                agent_source="ai_decision_engine",
            )
            return signal
        except (ValueError, KeyError) as e:
            logger.warning("ai_engine.validation_failed", error=str(e))
            return None

    @property
    def is_healthy(self) -> bool:
        return self._consecutive_errors < self._settings.api_error_threshold
