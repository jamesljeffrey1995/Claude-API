"""
Main Orchestrator.

Entry point that wires all modules together and runs the trading loop.
"""
from __future__ import annotations

import asyncio
import signal
from datetime import datetime, timezone

import structlog
import uvicorn

from agents.orchestrator import AgentOrchestrator
from ai_engine.decision_engine import AIDecisionEngine
from api.app import app, state as app_state
from brokers.base import create_broker
from config import get_settings
from core.event_bus import event_bus
from core.logging import setup_logging
from core.models import Timeframe
from db.database import init_db
from execution.engine import ExecutionEngine
from indicators.engine import IndicatorEngine
from market_data.engine import AlpacaWebSocketHandler, MarketDataEngine
from memory.agent_memory import MemoryStore
from monitoring.metrics import start_metrics_server
from risk.risk_manager import RiskManager

logger = structlog.get_logger(__name__)


class TradingOrchestrator:
    """
    Top-level coordinator. Runs the main trading loop:

    1. Market data arrives → bars complete
    2. Indicators computed
    3. AI analyses setup
    4. Multi-agent debate
    5. Risk check (deterministic)
    6. Execution (if approved)
    7. Memory updated
    """

    def __init__(self) -> None:
        self._settings = get_settings()
        self._running = False
        self._scan_interval = 60  # seconds between AI scans

        # Modules (initialised in start())
        self._broker = None
        self._market_data = None
        self._ws_handler = None
        self._indicator_engine = IndicatorEngine()
        self._ai_engine = None
        self._risk_manager = None
        self._execution = None
        self._memory = MemoryStore()
        self._agent_orchestrator = None

    async def start(self) -> None:
        """Initialise all modules and start the trading loop."""
        setup_logging()
        logger.info(
            "orchestrator.starting",
            mode=self._settings.trading_mode.value,
            is_live=self._settings.is_live,
        )

        # Metrics server
        start_metrics_server(self._settings.prometheus_port)

        # Database
        await init_db()

        # Event bus
        await event_bus.connect()
        await event_bus.start_listening()

        # Broker
        self._broker = create_broker(self._settings.broker)
        await self._broker.connect()

        # Market data
        self._market_data = MarketDataEngine(self._broker)
        watchlist = self._settings.watchlist.split(",") if self._settings.watchlist else ["AAPL", "MSFT", "TSLA", "SPY", "QQQ"]
        await self._market_data.start(watchlist)

        # WebSocket feed (background task — populates live quotes/bars)
        self._ws_handler = AlpacaWebSocketHandler(self._market_data)
        asyncio.create_task(self._ws_handler.connect(watchlist))

        # AI engine
        self._ai_engine = AIDecisionEngine()

        # Risk
        self._risk_manager = RiskManager()

        # Execution
        self._execution = ExecutionEngine(self._broker, self._risk_manager)

        # Multi-agent
        self._agent_orchestrator = AgentOrchestrator()

        # Inject into API state
        app_state.broker = self._broker
        app_state.risk_manager = self._risk_manager
        app_state.market_data = self._market_data
        app_state.orchestrator = self
        app_state.memory = self._memory
        app_state.start_time = datetime.now(timezone.utc)

        self._running = True

        logger.info(
            "orchestrator.started",
            watchlist=watchlist,
            scan_interval=self._scan_interval,
        )

    async def run_trading_loop(self) -> None:
        """Main scan loop — periodically evaluates watchlist for setups."""
        while self._running:
            try:
                if self._risk_manager and self._risk_manager.circuit_breaker.is_tripped:
                    logger.warning("orchestrator.circuit_breaker_tripped — skipping scan")
                    await asyncio.sleep(self._scan_interval)
                    continue

                await self._scan_watchlist()
            except Exception:
                logger.exception("orchestrator.scan_error")

            await asyncio.sleep(self._scan_interval)

    async def _scan_watchlist(self) -> None:
        """Evaluate each symbol in the watchlist."""
        if not self._market_data:
            return

        for symbol in self._market_data.watchlist:
            try:
                await self._evaluate_symbol(symbol)
            except Exception:
                logger.exception("orchestrator.evaluate_error", symbol=symbol)

    async def _evaluate_symbol(self, symbol: str) -> None:
        """Full pipeline for a single symbol."""
        # 1. Get market snapshot
        snapshot = self._market_data.get_snapshot(symbol)
        bars_1m = snapshot.bars.get(Timeframe.M1, []) if snapshot else []
        if snapshot is None or len(bars_1m) < 20:
            return  # Not enough data yet

        # 2. Compute indicators
        indicators = self._indicator_engine.compute_all(bars_1m)

        # 3. Get positions and account state
        positions = await self._broker.get_positions()
        account = await self._broker.get_account()

        position_list = []
        for p in positions:
            if hasattr(p, "__dict__"):
                position_list.append(vars(p))
            else:
                position_list.append(p)

        # 4. AI decision
        signal = await self._ai_engine.analyse(
            snapshot=snapshot,
            indicators=indicators,
            positions=position_list,
        )

        if signal is None or signal.action.value == "HOLD":
            return

        # 5. Multi-agent debate
        quote = snapshot.latest_quote
        debate_context = {
            "indicators": vars(indicators),
            "regime": indicators.regime if hasattr(indicators, "regime") else None,
            "portfolio_equity": account.get("equity", 0),
            "daily_pnl": account.get("day_pnl", 0),
            "open_positions": position_list,
            "is_market_open": True,  # TODO: check market hours
            "api_healthy": True,
            "circuit_breaker_tripped": self._risk_manager.circuit_breaker.is_tripped,
            "consecutive_losses": self._risk_manager.circuit_breaker.consecutive_losses,
            "spread_pct": quote.spread_pct if quote else None,
        }

        debate_result = await self._agent_orchestrator.debate(signal, debate_context)

        if not debate_result.approved:
            logger.info(
                "orchestrator.debate_rejected",
                symbol=symbol,
                reasons=debate_result.veto_reasons,
            )
            return

        # Apply size adjustments from agents
        if debate_result.adjustments.get("reduce_size_pct"):
            # This will be factored in by risk manager
            signal.metadata["size_reduction_pct"] = debate_result.adjustments["reduce_size_pct"]

        # 6. Execute (risk manager is called inside ExecutionEngine)
        result = await self._execution.process_signal(signal)

        if result:
            logger.info(
                "orchestrator.trade_executed",
                symbol=symbol,
                action=signal.action.value,
                confidence=signal.confidence,
            )

    async def stop(self) -> None:
        """Graceful shutdown."""
        self._running = False
        logger.info("orchestrator.stopping")

        if self._ws_handler:
            await self._ws_handler.disconnect()
        if self._market_data:
            await self._market_data.stop()
        if self._broker:
            await self._broker.disconnect()
        await event_bus.close()

        logger.info("orchestrator.stopped")


async def main() -> None:
    """Entry point."""
    orchestrator = TradingOrchestrator()
    await orchestrator.start()

    # Run API server and trading loop concurrently
    config = uvicorn.Config(
        app,
        host="0.0.0.0",
        port=8000,
        log_level="info",
    )
    server = uvicorn.Server(config)

    # Handle signals
    loop = asyncio.get_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(
            sig,
            lambda: asyncio.create_task(orchestrator.stop()),
        )

    await asyncio.gather(
        server.serve(),
        orchestrator.run_trading_loop(),
    )


if __name__ == "__main__":
    asyncio.run(main())
