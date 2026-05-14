"""
FastAPI Application.

REST API + WebSocket for dashboard, system control, and monitoring.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

import structlog
from fastapi import Depends, FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from config import get_settings
from core.event_bus import event_bus

logger = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Pydantic request/response models
# ---------------------------------------------------------------------------

class SystemStatus(BaseModel):
    trading_mode: str
    is_live: bool
    circuit_breaker_tripped: bool
    uptime_seconds: float
    open_positions: int
    daily_pnl: float
    daily_trades: int
    watchlist: list[str]
    timestamp: str


class KillSwitchRequest(BaseModel):
    confirm: bool = False
    reason: str = ""


class CircuitBreakerReset(BaseModel):
    confirm: bool = False


async def require_admin(x_admin_key: str | None = Header(None)) -> None:
    settings = get_settings()
    if settings.admin_api_key and x_admin_key != settings.admin_api_key:
        raise HTTPException(401, "Admin authentication required")


# ---------------------------------------------------------------------------
# App state (populated by main orchestrator at startup)
# ---------------------------------------------------------------------------

class AppState:
    """Shared state injected by the orchestrator."""

    broker: Any = None
    risk_manager: Any = None
    market_data: Any = None
    orchestrator: Any = None
    memory: Any = None
    start_time: datetime = datetime.now(timezone.utc)


state = AppState()


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("api.startup")
    yield
    logger.info("api.shutdown")


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

app = FastAPI(
    title="AI Trader",
    description="Autonomous AI Day-Trading System API",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Health & Status
# ---------------------------------------------------------------------------

@app.get("/health")
async def health():
    return {"status": "ok", "timestamp": datetime.now(timezone.utc).isoformat()}


@app.get("/api/status", response_model=SystemStatus)
async def system_status():
    """Full system status for dashboard."""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    uptime = (now - state.start_time).total_seconds()

    positions = []
    daily_pnl = 0.0
    if state.broker:
        try:
            positions = await state.broker.get_positions()
            account = await state.broker.get_account()
            daily_pnl = account.get("day_pnl", 0)
        except Exception:
            pass

    circuit_tripped = False
    daily_trades = 0
    if state.risk_manager:
        circuit_tripped = state.risk_manager.circuit_breaker.is_tripped
        daily_trades = state.risk_manager.circuit_breaker.daily_trade_count

    watchlist = list(state.market_data.watchlist) if state.market_data else []

    return SystemStatus(
        trading_mode=settings.trading_mode.value,
        is_live=settings.is_live,
        circuit_breaker_tripped=circuit_tripped,
        uptime_seconds=round(uptime, 1),
        open_positions=len(positions),
        daily_pnl=round(daily_pnl, 2),
        daily_trades=daily_trades,
        watchlist=watchlist,
        timestamp=now.isoformat(),
    )


# ---------------------------------------------------------------------------
# Positions & Trades
# ---------------------------------------------------------------------------

@app.get("/api/positions")
async def get_positions():
    """Current open positions."""
    if not state.broker:
        raise HTTPException(503, "Broker not connected")
    try:
        positions = await state.broker.get_positions()
        return {"positions": [vars(p) if hasattr(p, '__dict__') else p for p in positions]}
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/account")
async def get_account():
    """Broker account info."""
    if not state.broker:
        raise HTTPException(503, "Broker not connected")
    return await state.broker.get_account()


@app.get("/api/trades")
async def get_trades(limit: int = 50):
    """Recent trade history from database."""
    from db.database import TradeRecord, get_db
    from sqlalchemy import select

    try:
        async with get_db() as db:
            stmt = (
                select(TradeRecord)
                .order_by(TradeRecord.opened_at.desc())
                .limit(limit)
            )
            result = await db.execute(stmt)
            rows = result.scalars().all()
            return {
                "trades": [
                    {
                        "id": str(r.id),
                        "symbol": r.symbol,
                        "side": r.side,
                        "action": r.action,
                        "qty": r.qty,
                        "entry_price": r.entry_price,
                        "stop_loss": r.stop_loss,
                        "take_profit": r.take_profit,
                        "confidence": r.confidence,
                        "status": r.status,
                        "reasoning": r.reasoning,
                        "created_at": r.opened_at.isoformat() if r.opened_at else None,
                    }
                    for r in rows
                ]
            }
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/signals")
async def get_signals(limit: int = 50):
    """Recent AI signals (approved and rejected)."""
    from db.database import SignalLog, get_db
    from sqlalchemy import select

    try:
        async with get_db() as db:
            stmt = (
                select(SignalLog)
                .order_by(SignalLog.timestamp.desc())
                .limit(limit)
            )
            result = await db.execute(stmt)
            rows = result.scalars().all()
            return {
                "signals": [
                    {
                        "id": str(r.id),
                        "symbol": r.symbol,
                        "action": r.action,
                        "confidence": r.confidence,
                        "entry": r.entry,
                        "stop_loss": r.stop_loss,
                        "take_profit": r.take_profit,
                        "risk_approved": r.risk_approved,
                        "risk_reasons": r.risk_reasons,
                        "reasoning": r.reasoning,
                        "executed": r.executed,
                        "created_at": r.timestamp.isoformat() if r.timestamp else None,
                    }
                    for r in rows
                ]
            }
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# Performance & Memory
# ---------------------------------------------------------------------------

@app.get("/api/performance")
async def get_performance():
    """Trading performance from agent memory."""
    if not state.memory:
        return {"message": "Memory not initialised"}
    return await state.memory.get_setup_performance(days_back=30)


@app.get("/api/memory")
async def get_memory(memory_type: str | None = None, limit: int = 20):
    """Agent memory entries."""
    if not state.memory:
        return {"memories": []}
    return {
        "memories": await state.memory.recall(
            memory_type=memory_type, limit=limit
        )
    }


# ---------------------------------------------------------------------------
# System Control
# ---------------------------------------------------------------------------

@app.post("/api/kill-switch")
async def kill_switch(req: KillSwitchRequest, _: None = Depends(require_admin)):
    """
    Emergency kill switch — closes all positions and disables trading.
    Requires explicit confirmation.
    """
    if not req.confirm:
        raise HTTPException(400, "Must set confirm=true to activate kill switch")

    logger.critical("api.kill_switch_activated", reason=req.reason)

    # Trip circuit breaker
    if state.risk_manager:
        state.risk_manager.circuit_breaker._trip("Kill switch activated: " + req.reason)

    # Close all positions
    if state.broker:
        try:
            positions = await state.broker.get_positions()
            for pos in positions:
                symbol = pos.symbol if hasattr(pos, "symbol") else pos.get("symbol")
                if symbol:
                    await state.broker.close_position(symbol)
                    logger.info("api.position_closed", symbol=symbol)
        except Exception:
            logger.exception("api.kill_switch_close_failed")

    await event_bus.publish(event_bus.CIRCUIT_BREAKER, {
        "action": "kill_switch",
        "reason": req.reason,
    })

    return {"status": "kill_switch_activated", "reason": req.reason}


@app.post("/api/circuit-breaker/reset")
async def reset_circuit_breaker(req: CircuitBreakerReset, _: None = Depends(require_admin)):
    """Manually reset the circuit breaker after human review."""
    if not req.confirm:
        raise HTTPException(400, "Must set confirm=true")
    if state.risk_manager:
        state.risk_manager.circuit_breaker.manual_reset()
        logger.info("api.circuit_breaker_reset")
        return {"status": "circuit_breaker_reset"}
    raise HTTPException(503, "Risk manager not initialised")


# ---------------------------------------------------------------------------
# WebSocket — live event stream for dashboard
# ---------------------------------------------------------------------------

@app.websocket("/ws/events")
async def event_stream(ws: WebSocket):
    """
    Stream live events to the dashboard via WebSocket.
    Subscribes to all event bus channels.
    """
    await ws.accept()
    queue: list[dict] = []

    channels = [
        event_bus.MARKET_DATA,
        event_bus.TRADE_SIGNAL,
        event_bus.RISK_CHECK,
        event_bus.ORDER_UPDATE,
        event_bus.CIRCUIT_BREAKER,
        event_bus.SYSTEM_HEALTH,
    ]

    def make_handler(channel: str):
        async def handler(data: dict) -> None:
            queue.append({
                "channel": channel,
                "data": data,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
        return handler

    handlers = {ch: make_handler(ch) for ch in channels}
    for ch, h in handlers.items():
        event_bus.subscribe(ch, h)

    try:
        while True:
            # Flush queued events
            while queue:
                event = queue.pop(0)
                await ws.send_json(event)
            await asyncio.sleep(0.1)
    except WebSocketDisconnect:
        logger.info("ws.client_disconnected")
    except Exception:
        logger.exception("ws.error")
    finally:
        for ch, h in handlers.items():
            event_bus.unsubscribe(ch, h)
