"""
Autonomous Agent Memory.

Persistent memory system so Claude can learn from its own trading history.
Stores trade outcomes, market regime observations, setup performance,
and generates daily/weekly summaries for context injection.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import structlog
from sqlalchemy import select, func

from core.models import Action, MarketRegime
from db.database import AgentMemory, TradeRecord, get_db

logger = structlog.get_logger(__name__)


class MemoryStore:
    """
    Agent memory backed by PostgreSQL.

    Memory types:
    - trade_outcome: Outcome of a specific trade (win/loss, context, lessons)
    - regime_observation: Market regime detection + how it affected performance
    - setup_pattern: Recurring setup patterns and their success rates
    - daily_summary: End-of-day AI-generated reflection
    - weekly_review: Weekly performance review and strategy adjustments
    """

    MEMORY_TYPES = (
        "trade_outcome",
        "regime_observation",
        "setup_pattern",
        "daily_summary",
        "weekly_review",
    )

    AGENT_NAME = "memory_store"

    async def store(
        self,
        memory_type: str,
        content: dict[str, Any],
        symbol: str | None = None,
        tags: list[str] | None = None,
    ) -> str:
        """Store a memory and return its ID."""
        mem_id = str(uuid4())
        try:
            async with get_db() as db:
                # Embed symbol and tags inside content since the ORM model
                # uses agent_name + memory_type + content (JSONB).
                payload = dict(content)
                if symbol:
                    payload["_symbol"] = symbol
                if tags:
                    payload["_tags"] = tags
                record = AgentMemory(
                    id=mem_id,
                    agent_name=self.AGENT_NAME,
                    memory_type=memory_type,
                    content=payload,
                )
                db.add(record)
            logger.debug("memory.stored", type=memory_type, symbol=symbol)
        except Exception:
            logger.exception("memory.store_failed")
        return mem_id

    async def recall(
        self,
        memory_type: str | None = None,
        symbol: str | None = None,
        limit: int = 20,
        days_back: int = 30,
    ) -> list[dict[str, Any]]:
        """Recall recent memories, optionally filtered."""
        cutoff = datetime.now(timezone.utc) - timedelta(days=days_back)
        try:
            async with get_db() as db:
                stmt = select(AgentMemory).where(
                    AgentMemory.created_at >= cutoff
                ).order_by(AgentMemory.created_at.desc()).limit(limit)

                if memory_type:
                    stmt = stmt.where(AgentMemory.memory_type == memory_type)

                result = await db.execute(stmt)
                rows = result.scalars().all()

                memories = []
                for r in rows:
                    payload = r.content or {}
                    row_symbol = payload.get("_symbol")
                    row_tags = payload.get("_tags", [])
                    if symbol and row_symbol != symbol:
                        continue
                    user_content = {k: v for k, v in payload.items() if not k.startswith("_")}
                    memories.append({
                        "id": str(r.id),
                        "type": r.memory_type,
                        "symbol": row_symbol,
                        "content": user_content,
                        "tags": row_tags,
                        "created_at": r.created_at.isoformat(),
                    })
                return memories
        except Exception:
            logger.exception("memory.recall_failed")
            return []

    async def record_trade_outcome(
        self,
        symbol: str,
        action: Action,
        entry_price: float,
        exit_price: float,
        pnl: float,
        confidence: int,
        reasoning: list[str],
        regime: MarketRegime | None = None,
        lessons: str = "",
    ) -> str:
        """Record a completed trade's outcome for learning."""
        won = pnl > 0
        return await self.store(
            memory_type="trade_outcome",
            symbol=symbol,
            content={
                "action": action.value,
                "entry": entry_price,
                "exit": exit_price,
                "pnl": round(pnl, 2),
                "pnl_pct": round((exit_price - entry_price) / entry_price * 100, 2)
                if entry_price
                else 0,
                "won": won,
                "confidence": confidence,
                "reasoning": reasoning,
                "regime": regime.value if regime else "unknown",
                "lessons": lessons,
            },
            tags=["win" if won else "loss", action.value],
        )

    async def record_regime_observation(
        self,
        regime: MarketRegime,
        context: dict[str, Any],
    ) -> str:
        """Record a market regime observation."""
        return await self.store(
            memory_type="regime_observation",
            content={
                "regime": regime.value,
                **context,
            },
            tags=[regime.value],
        )

    async def get_setup_performance(
        self,
        days_back: int = 30,
    ) -> dict[str, Any]:
        """
        Compute win rates and performance by setup type.
        Used by AI to adjust confidence and strategy.
        """
        outcomes = await self.recall(
            memory_type="trade_outcome",
            days_back=days_back,
            limit=200,
        )

        if not outcomes:
            return {"total_trades": 0, "message": "No trade history yet"}

        wins = [o for o in outcomes if o["content"].get("won")]
        losses = [o for o in outcomes if not o["content"].get("won")]

        # Performance by regime
        by_regime: dict[str, dict] = {}
        for o in outcomes:
            regime = o["content"].get("regime", "unknown")
            if regime not in by_regime:
                by_regime[regime] = {"wins": 0, "losses": 0, "total_pnl": 0}
            if o["content"].get("won"):
                by_regime[regime]["wins"] += 1
            else:
                by_regime[regime]["losses"] += 1
            by_regime[regime]["total_pnl"] += o["content"].get("pnl", 0)

        # Performance by action
        by_action: dict[str, dict] = {}
        for o in outcomes:
            action = o["content"].get("action", "unknown")
            if action not in by_action:
                by_action[action] = {"wins": 0, "losses": 0, "total_pnl": 0}
            if o["content"].get("won"):
                by_action[action]["wins"] += 1
            else:
                by_action[action]["losses"] += 1
            by_action[action]["total_pnl"] += o["content"].get("pnl", 0)

        # Average confidence for wins vs losses
        win_confs = [o["content"].get("confidence", 0) for o in wins]
        loss_confs = [o["content"].get("confidence", 0) for o in losses]

        return {
            "total_trades": len(outcomes),
            "win_rate": round(len(wins) / len(outcomes) * 100, 1),
            "total_pnl": round(sum(o["content"].get("pnl", 0) for o in outcomes), 2),
            "avg_win": round(
                sum(o["content"].get("pnl", 0) for o in wins) / len(wins), 2
            ) if wins else 0,
            "avg_loss": round(
                sum(o["content"].get("pnl", 0) for o in losses) / len(losses), 2
            ) if losses else 0,
            "avg_win_confidence": round(sum(win_confs) / len(win_confs), 1) if win_confs else 0,
            "avg_loss_confidence": round(sum(loss_confs) / len(loss_confs), 1) if loss_confs else 0,
            "by_regime": by_regime,
            "by_action": by_action,
        }

    async def build_context_for_ai(
        self,
        symbol: str | None = None,
        limit: int = 10,
    ) -> str:
        """
        Build a concise memory context string for injection into
        the AI decision engine's prompt.
        """
        parts: list[str] = []

        # Recent performance stats
        perf = await self.get_setup_performance(days_back=14)
        if perf.get("total_trades", 0) > 0:
            parts.append(
                f"PERFORMANCE (14d): {perf['total_trades']} trades, "
                f"{perf['win_rate']}% win rate, "
                f"PnL ${perf['total_pnl']}, "
                f"avg win ${perf['avg_win']}, avg loss ${perf['avg_loss']}"
            )

        # Recent trade outcomes for this symbol
        if symbol:
            recent = await self.recall(
                memory_type="trade_outcome",
                symbol=symbol,
                limit=5,
                days_back=14,
            )
            if recent:
                lines = []
                for r in recent:
                    c = r["content"]
                    outcome = "WIN" if c.get("won") else "LOSS"
                    lines.append(
                        f"  {outcome} {c.get('action','')} "
                        f"PnL ${c.get('pnl',0)} conf={c.get('confidence',0)}"
                    )
                parts.append(f"RECENT {symbol} TRADES:\n" + "\n".join(lines))

        # Latest daily summary
        summaries = await self.recall(
            memory_type="daily_summary",
            limit=1,
            days_back=7,
        )
        if summaries:
            parts.append(f"LAST DAILY REVIEW: {summaries[0]['content'].get('summary', '')}")

        # Regime observations
        regimes = await self.recall(
            memory_type="regime_observation",
            limit=3,
            days_back=7,
        )
        if regimes:
            regime_str = ", ".join(
                r["content"].get("regime", "?") for r in regimes
            )
            parts.append(f"RECENT REGIMES: {regime_str}")

        return "\n\n".join(parts) if parts else "No trading history yet."
