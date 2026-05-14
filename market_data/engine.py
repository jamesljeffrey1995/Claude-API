"""
Market Data Engine.

Handles real-time WebSocket feeds, OHLCV bar aggregation,
multi-timeframe support, and market snapshot assembly.
"""
from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any, Callable

import structlog

from config import get_settings
from core.event_bus import event_bus
from core.models import Bar, MarketSnapshot, Quote, Timeframe

logger = structlog.get_logger(__name__)


class BarAggregator:
    """
    Aggregates tick/quote data into OHLCV bars at multiple timeframes.
    Maintains rolling windows for indicator computation.
    """

    MAX_BARS = 500  # rolling window per symbol per timeframe

    def __init__(self) -> None:
        # bars[symbol][timeframe] = deque of Bar
        self._bars: dict[str, dict[Timeframe, deque[Bar]]] = defaultdict(
            lambda: {tf: deque(maxlen=self.MAX_BARS) for tf in Timeframe}
        )
        self._current: dict[str, dict[Timeframe, dict[str, Any]]] = defaultdict(dict)

    def ingest_trade(self, symbol: str, price: float, volume: float, ts: datetime) -> list[Bar]:
        """
        Ingest a trade tick → update all timeframe candles.
        Returns list of completed bars (if any timeframe boundary crossed).
        """
        completed: list[Bar] = []

        for tf in Timeframe:
            bucket = self._bucket_key(ts, tf)
            current = self._current[symbol].get(tf)

            if current is None or current["bucket"] != bucket:
                # Close previous bar if exists
                if current is not None:
                    bar = self._finalise_bar(symbol, tf, current)
                    self._bars[symbol][tf].append(bar)
                    completed.append(bar)
                # Start new bar
                self._current[symbol][tf] = {
                    "bucket": bucket,
                    "open": price,
                    "high": price,
                    "low": price,
                    "close": price,
                    "volume": volume,
                    "ts": ts,
                }
            else:
                current["high"] = max(current["high"], price)
                current["low"] = min(current["low"], price)
                current["close"] = price
                current["volume"] += volume

        return completed

    def ingest_bar(self, symbol: str, tf: Timeframe, bar: Bar) -> None:
        """Directly ingest a pre-formed bar (e.g. from REST backfill)."""
        self._bars[symbol][tf].append(bar)

    def get_bars(self, symbol: str, tf: Timeframe, limit: int = 200) -> list[Bar]:
        """Return recent bars for a symbol/timeframe."""
        bars = self._bars[symbol][tf]
        return list(bars)[-limit:]

    def _bucket_key(self, ts: datetime, tf: Timeframe) -> str:
        """Compute bucket key for a timestamp at given timeframe."""
        minutes = {
            Timeframe.M1: 1,
            Timeframe.M5: 5,
            Timeframe.M15: 15,
            Timeframe.H1: 60,
            Timeframe.H4: 240,
            Timeframe.D1: 1440,
        }
        m = minutes[tf]
        total_min = ts.hour * 60 + ts.minute
        bucket_min = (total_min // m) * m
        return f"{ts.date()}_{bucket_min:04d}"

    def _finalise_bar(self, symbol: str, tf: Timeframe, data: dict) -> Bar:
        return Bar(
            symbol=symbol,
            timeframe=tf,
            timestamp=data["ts"],
            open=data["open"],
            high=data["high"],
            low=data["low"],
            close=data["close"],
            volume=data["volume"],
        )


class MarketDataEngine:
    """
    Coordinates real-time data ingestion and distribution.

    Responsibilities:
    - Connect to broker WebSocket feeds
    - Aggregate ticks into bars
    - Build MarketSnapshot objects for AI consumption
    - Publish events on the event bus
    - Manage watchlist and subscriptions
    """

    def __init__(self, broker: Any) -> None:
        self._broker = broker
        self._settings = get_settings()
        self._aggregator = BarAggregator()
        self._quotes: dict[str, Quote] = {}
        self._watchlist: set[str] = set()
        self._callbacks: list[Callable] = []
        self._running = False

    async def start(self, watchlist: list[str]) -> None:
        """Start ingesting data for the given symbols."""
        self._watchlist = set(watchlist)
        self._running = True

        # Backfill recent bars from REST API
        await self._backfill(watchlist)

        logger.info("market_data.started", symbols=watchlist)

    async def stop(self) -> None:
        self._running = False
        logger.info("market_data.stopped")

    async def _backfill(self, symbols: list[str]) -> None:
        """Pull recent historical bars from broker REST API."""
        for symbol in symbols:
            try:
                bars = await self._broker.get_bars(
                    symbol=symbol,
                    timeframe=Timeframe.M1,
                    limit=200,
                )
                for bar in bars:
                    self._aggregator.ingest_bar(symbol, Timeframe.M1, bar)
                logger.info("market_data.backfill_done", symbol=symbol, bars=len(bars))
            except Exception:
                logger.exception("market_data.backfill_failed", symbol=symbol)

    async def on_trade(self, symbol: str, price: float, volume: float, ts: datetime) -> None:
        """
        Called by the WebSocket handler on each trade tick.
        Aggregates into bars and publishes completed bars.
        """
        if not self._running:
            return

        completed = self._aggregator.ingest_trade(symbol, price, volume, ts)

        # Update latest quote (trade ticks have no spread; use price for both sides)
        self._quotes[symbol] = Quote(
            symbol=symbol,
            bid=price,
            ask=price,
            bid_size=0.0,
            ask_size=0.0,
            timestamp=ts,
        )

        # Publish completed bars
        for bar in completed:
            await event_bus.publish(event_bus.MARKET_DATA, {
                "type": "bar",
                "symbol": bar.symbol,
                "timeframe": bar.timeframe.value,
                "open": bar.open,
                "high": bar.high,
                "low": bar.low,
                "close": bar.close,
                "volume": bar.volume,
            })

    async def on_quote(
        self, symbol: str, bid: float, ask: float, ts: datetime,
        bid_size: float = 0.0, ask_size: float = 0.0,
    ) -> None:
        """Called on quote updates."""
        self._quotes[symbol] = Quote(
            symbol=symbol,
            bid=bid,
            ask=ask,
            bid_size=bid_size,
            ask_size=ask_size,
            timestamp=ts,
        )

    def get_snapshot(self, symbol: str) -> MarketSnapshot | None:
        """
        Build a complete market snapshot for AI consumption.
        Includes multi-timeframe bars and latest quote.
        """
        quote = self._quotes.get(symbol)
        if quote is None:
            return None

        return MarketSnapshot(
            symbol=symbol,
            latest_quote=quote,
            bars={
                Timeframe.M1: self._aggregator.get_bars(symbol, Timeframe.M1, 200),
                Timeframe.M5: self._aggregator.get_bars(symbol, Timeframe.M5, 100),
                Timeframe.M15: self._aggregator.get_bars(symbol, Timeframe.M15, 50),
                Timeframe.H1: self._aggregator.get_bars(symbol, Timeframe.H1, 24),
            },
            timestamp=datetime.now(timezone.utc),
        )

    @property
    def watchlist(self) -> set[str]:
        return self._watchlist


class AlpacaWebSocketHandler:
    """
    WebSocket integration for Alpaca real-time trades/quotes.
    Connects to Alpaca's streaming API and dispatches to MarketDataEngine.
    """

    def __init__(self, market_data: MarketDataEngine) -> None:
        self._md = market_data
        self._settings = get_settings()
        self._ws = None
        self._running = False

    async def connect(self, symbols: list[str]) -> None:
        """
        Connect to Alpaca WebSocket and subscribe.
        Uses alpaca-py TradingStream or raw websocket.
        """
        try:
            from alpaca.data.live import StockDataStream

            self._ws = StockDataStream(
                self._settings.alpaca_api_key,
                self._settings.alpaca_secret_key,
                feed="iex" if not self._settings.is_live else "sip",
            )

            # Register handlers
            for symbol in symbols:
                self._ws.subscribe_trades(self._handle_trade, symbol)
                self._ws.subscribe_quotes(self._handle_quote, symbol)

            self._running = True
            logger.info("websocket.connected", provider="alpaca", symbols=symbols)

            # run() is the public blocking entry point for the stream
            await self._ws.run()

        except Exception:
            logger.exception("websocket.connection_failed")
            raise

    async def _handle_trade(self, trade: Any) -> None:
        await self._md.on_trade(
            symbol=trade.symbol,
            price=float(trade.price),
            volume=float(trade.size),
            ts=trade.timestamp,
        )

    async def _handle_quote(self, quote: Any) -> None:
        await self._md.on_quote(
            symbol=quote.symbol,
            bid=float(quote.bid_price),
            ask=float(quote.ask_price),
            ts=quote.timestamp,
            bid_size=float(getattr(quote, "bid_size", 0)),
            ask_size=float(getattr(quote, "ask_size", 0)),
        )

    async def disconnect(self) -> None:
        self._running = False
        if self._ws:
            await self._ws.close()
            logger.info("websocket.disconnected")
