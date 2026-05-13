"""
Trade Execution Engine.

Handles the lifecycle from approved signal → order → fill → position tracking.
Implements retries, bracket orders, and latency monitoring.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

import structlog
from tenacity import retry, stop_after_attempt, wait_exponential

from brokers.base import BaseBroker
from config import get_settings
from core.event_bus import event_bus
from core.models import (
    Action, OrderRequest, OrderResult, OrderStatus, OrderType,
    Position, RiskCheckResult, Side, TradeSignal,
)
from db.database import SignalLog, TradeRecord, get_db
from risk.risk_manager import RiskManager

logger = structlog.get_logger(__name__)


class ExecutionEngine:
    """
    Bridges AI signals → risk checks → broker orders.

    Flow:
    1. Receive TradeSignal from AI engine
    2. Run through RiskManager
    3. If approved, build OrderRequest
    4. Submit to broker with retry logic
    5. Track fill status
    6. Update positions and log
    7. Publish events for monitoring
    """

    def __init__(
        self,
        broker: BaseBroker,
        risk_manager: RiskManager,
    ) -> None:
        self._broker = broker
        self._risk = risk_manager
        self._settings = get_settings()
        self._pending_orders: dict[str, OrderResult] = {}

    async def process_signal(self, signal: TradeSignal) -> OrderResult | None:
        """
        Full pipeline: signal → risk check → order → result.
        """
        # Step 1: Get current portfolio state
        account = await self._broker.get_account()
        positions = await self._broker.get_positions()
        equity = account.get("equity", 0)
        daily_pnl = account.get("day_pnl", 0)

        # Step 2: Risk check (DETERMINISTIC — AI cannot bypass)
        risk_result = self._risk.check(
            signal=signal,
            portfolio_equity=equity,
            open_positions=positions,
            daily_pnl=daily_pnl,
        )

        # Log the signal regardless of approval
        await self._log_signal(signal, risk_result)

        if not risk_result.approved:
            logger.warning(
                "execution.signal_rejected",
                symbol=signal.symbol,
                reasons=risk_result.reasons,
            )
            await event_bus.publish(event_bus.RISK_CHECK, {
                "signal_id": str(signal.id),
                "symbol": signal.symbol,
                "approved": False,
                "reasons": risk_result.reasons,
            })
            return None

        # Step 3: Build and submit order
        if signal.action == Action.EXIT:
            return await self._handle_exit(signal)
        elif signal.action == Action.REDUCE:
            return await self._handle_reduce(signal, positions)
        elif signal.action in (Action.BUY, Action.SELL):
            return await self._handle_entry(signal, risk_result)
        else:
            logger.info("execution.hold_signal", symbol=signal.symbol)
            return None

    async def _handle_entry(
        self, signal: TradeSignal, risk_result: RiskCheckResult,
    ) -> OrderResult | None:
        """Submit a new entry order with bracket legs."""
        order = OrderRequest(
            signal_id=signal.id,
            symbol=signal.symbol,
            side=Side.BUY if signal.action == Action.BUY else Side.SELL,
            qty=risk_result.adjusted_qty,
            order_type=OrderType.LIMIT,
            limit_price=signal.entry,
            take_profit_price=signal.take_profit,
            stop_loss_price=signal.stop_loss,
        )

        result = await self._submit_with_retry(order)

        if result and result.status not in (OrderStatus.FAILED, OrderStatus.REJECTED):
            await self._log_trade(signal, result)
            await event_bus.publish(event_bus.ORDER_UPDATE, {
                "signal_id": str(signal.id),
                "symbol": signal.symbol,
                "side": order.side.value,
                "qty": order.qty,
                "status": result.status.value,
                "broker_order_id": result.broker_order_id,
            })

        return result

    async def _handle_exit(self, signal: TradeSignal) -> OrderResult | None:
        """Close entire position."""
        result = await self._broker.close_position(signal.symbol)
        if result:
            logger.info("execution.position_closed", symbol=signal.symbol)
        return result

    async def _handle_reduce(
        self, signal: TradeSignal, positions: list[Position],
    ) -> OrderResult | None:
        """Reduce position by 50%."""
        matching = [p for p in positions if p.symbol == signal.symbol]
        if not matching:
            logger.warning("execution.no_position_to_reduce", symbol=signal.symbol)
            return None

        pos = matching[0]
        reduce_qty = max(1, int(pos.qty * 0.5))
        exit_side = Side.SELL if pos.side == Side.BUY else Side.BUY

        order = OrderRequest(
            signal_id=signal.id,
            symbol=signal.symbol,
            side=exit_side,
            qty=reduce_qty,
            order_type=OrderType.MARKET,
        )
        return await self._submit_with_retry(order)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.5, max=5),
        reraise=True,
    )
    async def _submit_with_retry(self, order: OrderRequest) -> OrderResult:
        """Submit order with exponential backoff retry."""
        return await self._broker.submit_order(order)

    async def _log_signal(
        self, signal: TradeSignal, risk_result: RiskCheckResult,
    ) -> None:
        """Persist every signal + risk decision to DB."""
        try:
            async with get_db() as db:
                record = SignalLog(
                    id=signal.id,
                    symbol=signal.symbol,
                    action=signal.action.value,
                    confidence=signal.confidence,
                    entry=signal.entry,
                    stop_loss=signal.stop_loss,
                    take_profit=signal.take_profit,
                    risk_reward=signal.risk_reward,
                    reasoning=signal.reasoning,
                    risk_approved=risk_result.approved,
                    risk_reasons=risk_result.reasons,
                    executed=False,
                    raw_ai_response=signal.metadata.get("raw_response", ""),
                )
                db.add(record)
        except Exception:
            logger.exception("execution.log_signal_failed")

    async def _log_trade(
        self, signal: TradeSignal, result: OrderResult,
    ) -> None:
        """Persist executed trade to DB and mark the signal log as executed."""
        try:
            async with get_db() as db:
                record = TradeRecord(
                    signal_id=signal.id,
                    symbol=signal.symbol,
                    side=result.side.value,
                    action=signal.action.value,
                    qty=result.qty,
                    entry_price=signal.entry,
                    stop_loss=signal.stop_loss,
                    take_profit=signal.take_profit,
                    confidence=signal.confidence,
                    status=result.status.value,
                    reasoning=signal.reasoning,
                    broker_order_id=result.broker_order_id,
                    latency_ms=result.latency_ms,
                )
                db.add(record)
                # Mark the corresponding signal log as executed
                from sqlalchemy import update
                await db.execute(
                    update(SignalLog)
                    .where(SignalLog.id == signal.id)
                    .values(executed=True)
                )
        except Exception:
            logger.exception("execution.log_trade_failed")
