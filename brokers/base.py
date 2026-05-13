"""
Broker abstraction layer.

Every broker implements BaseBroker.  The execution engine only talks to
this interface — swapping Alpaca for IB or Binance is a config change.
"""
from __future__ import annotations

import abc
import time
from datetime import datetime
from typing import Any
from uuid import UUID

import structlog

from config import get_settings
from core.models import (
    Bar, OrderRequest, OrderResult, OrderStatus, OrderType,
    Position, Quote, Side, Timeframe,
)

logger = structlog.get_logger(__name__)


class BaseBroker(abc.ABC):
    """Interface every broker adapter must implement."""

    @abc.abstractmethod
    async def connect(self) -> None: ...

    @abc.abstractmethod
    async def disconnect(self) -> None: ...

    @abc.abstractmethod
    async def get_account(self) -> dict[str, Any]: ...

    @abc.abstractmethod
    async def get_positions(self) -> list[Position]: ...

    @abc.abstractmethod
    async def submit_order(self, order: OrderRequest) -> OrderResult: ...

    @abc.abstractmethod
    async def cancel_order(self, broker_order_id: str) -> bool: ...

    @abc.abstractmethod
    async def get_order_status(self, broker_order_id: str) -> OrderResult: ...

    @abc.abstractmethod
    async def get_bars(
        self, symbol: str, timeframe: Timeframe, limit: int = 200,
    ) -> list[Bar]: ...

    @abc.abstractmethod
    async def get_quote(self, symbol: str) -> Quote: ...

    @abc.abstractmethod
    async def close_position(self, symbol: str) -> OrderResult | None: ...


class AlpacaBroker(BaseBroker):
    """Alpaca Markets broker adapter."""

    def __init__(self) -> None:
        self._settings = get_settings()
        self._trading_client = None
        self._data_client = None

    async def connect(self) -> None:
        from alpaca.trading.client import TradingClient
        from alpaca.data.historical import StockHistoricalDataClient

        self._trading_client = TradingClient(
            api_key=self._settings.alpaca_api_key,
            secret_key=self._settings.alpaca_secret_key,
            paper=not self._settings.is_live,
        )
        self._data_client = StockHistoricalDataClient(
            api_key=self._settings.alpaca_api_key,
            secret_key=self._settings.alpaca_secret_key,
        )
        logger.info(
            "broker.alpaca.connected",
            paper=not self._settings.is_live,
        )

    async def disconnect(self) -> None:
        logger.info("broker.alpaca.disconnected")

    async def get_account(self) -> dict[str, Any]:
        acct = self._trading_client.get_account()
        return {
            "equity": float(acct.equity),
            "cash": float(acct.cash),
            "buying_power": float(acct.buying_power),
            "portfolio_value": float(acct.portfolio_value),
            "day_pnl": float(acct.equity) - float(acct.last_equity),
            "day_pnl_pct": (
                (float(acct.equity) - float(acct.last_equity))
                / float(acct.last_equity) * 100
                if float(acct.last_equity) > 0 else 0
            ),
        }

    async def get_positions(self) -> list[Position]:
        raw_positions = self._trading_client.get_all_positions()
        positions = []
        for p in raw_positions:
            positions.append(Position(
                symbol=p.symbol,
                side=Side.BUY if float(p.qty) > 0 else Side.SELL,
                qty=abs(float(p.qty)),
                avg_entry=float(p.avg_entry_price),
                current_price=float(p.current_price),
                unrealised_pnl=float(p.unrealized_pl),
                market_value=float(p.market_value),
            ))
        return positions

    async def submit_order(self, order: OrderRequest) -> OrderResult:
        from alpaca.trading.requests import (
            LimitOrderRequest, MarketOrderRequest, StopLimitOrderRequest,
            StopOrderRequest, TakeProfitRequest, StopLossRequest,
        )
        from alpaca.trading.enums import OrderSide, TimeInForce

        t0 = time.monotonic()
        side = OrderSide.BUY if order.side == Side.BUY else OrderSide.SELL
        tif = TimeInForce.DAY

        try:
            if order.order_type == OrderType.MARKET:
                req = MarketOrderRequest(
                    symbol=order.symbol,
                    qty=order.qty,
                    side=side,
                    time_in_force=tif,
                )
            elif order.order_type == OrderType.LIMIT:
                bracket_kwargs = {}
                if order.take_profit_price is not None and order.stop_loss_price is not None:
                    bracket_kwargs = {
                        "order_class": "bracket",
                        "take_profit": TakeProfitRequest(limit_price=order.take_profit_price),
                        "stop_loss": StopLossRequest(stop_price=order.stop_loss_price),
                    }
                req = LimitOrderRequest(
                    symbol=order.symbol,
                    qty=order.qty,
                    side=side,
                    time_in_force=tif,
                    limit_price=order.limit_price,
                    **bracket_kwargs,
                )
            elif order.order_type == OrderType.STOP:
                req = StopOrderRequest(
                    symbol=order.symbol,
                    qty=order.qty,
                    side=side,
                    time_in_force=tif,
                    stop_price=order.stop_price,
                )
            elif order.order_type == OrderType.STOP_LIMIT:
                req = StopLimitOrderRequest(
                    symbol=order.symbol,
                    qty=order.qty,
                    side=side,
                    time_in_force=tif,
                    stop_price=order.stop_price,
                    limit_price=order.limit_price,
                )
            else:
                raise ValueError(f"Unsupported order type: {order.order_type}")

            result = self._trading_client.submit_order(req)
            latency_ms = (time.monotonic() - t0) * 1000

            logger.info(
                "broker.alpaca.order_submitted",
                symbol=order.symbol,
                side=order.side.value,
                qty=order.qty,
                order_id=result.id,
                latency_ms=round(latency_ms, 1),
            )

            return OrderResult(
                broker_order_id=str(result.id),
                signal_id=order.signal_id,
                symbol=order.symbol,
                side=order.side,
                qty=order.qty,
                filled_qty=float(result.filled_qty or 0),
                avg_fill_price=float(result.filled_avg_price) if result.filled_avg_price else None,
                status=self._map_status(result.status.value),
                latency_ms=latency_ms,
            )

        except Exception as e:
            latency_ms = (time.monotonic() - t0) * 1000
            logger.error("broker.alpaca.order_failed", error=str(e), symbol=order.symbol)
            return OrderResult(
                broker_order_id="",
                signal_id=order.signal_id,
                symbol=order.symbol,
                side=order.side,
                qty=order.qty,
                status=OrderStatus.FAILED,
                latency_ms=latency_ms,
            )

    async def cancel_order(self, broker_order_id: str) -> bool:
        try:
            self._trading_client.cancel_order_by_id(broker_order_id)
            return True
        except Exception as e:
            logger.error("broker.alpaca.cancel_failed", order_id=broker_order_id, error=str(e))
            return False

    async def get_order_status(self, broker_order_id: str) -> OrderResult:
        order = self._trading_client.get_order_by_id(broker_order_id)
        return OrderResult(
            broker_order_id=str(order.id),
            signal_id=UUID(int=0),  # placeholder
            symbol=order.symbol,
            side=Side.BUY if order.side.value == "buy" else Side.SELL,
            qty=float(order.qty),
            filled_qty=float(order.filled_qty or 0),
            avg_fill_price=float(order.filled_avg_price) if order.filled_avg_price else None,
            status=self._map_status(order.status.value),
        )

    async def get_bars(
        self, symbol: str, timeframe: Timeframe, limit: int = 200,
    ) -> list[Bar]:
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame as AlpacaTF

        tf_map = {
            Timeframe.M1: AlpacaTF.Minute,
            Timeframe.M5: AlpacaTF(5, "Min"),
            Timeframe.M15: AlpacaTF(15, "Min"),
            Timeframe.H1: AlpacaTF.Hour,
            Timeframe.H4: AlpacaTF(4, "Hour"),
            Timeframe.D1: AlpacaTF.Day,
        }
        if timeframe not in tf_map:
            raise ValueError(f"Unsupported timeframe: {timeframe}")
        alpaca_tf = tf_map[timeframe]

        req = StockBarsRequest(
            symbol_or_symbols=symbol,
            timeframe=alpaca_tf,
            limit=limit,
        )
        data = self._data_client.get_stock_bars(req)
        bars = []
        for bar in data[symbol]:
            bars.append(Bar(
                symbol=symbol,
                timestamp=bar.timestamp,
                timeframe=timeframe,
                open=float(bar.open),
                high=float(bar.high),
                low=float(bar.low),
                close=float(bar.close),
                volume=float(bar.volume),
                vwap=float(bar.vwap) if bar.vwap else None,
            ))
        return bars

    async def get_quote(self, symbol: str) -> Quote:
        from alpaca.data.requests import StockLatestQuoteRequest

        req = StockLatestQuoteRequest(symbol_or_symbols=symbol)
        data = self._data_client.get_stock_latest_quote(req)
        q = data[symbol]
        return Quote(
            symbol=symbol,
            timestamp=q.timestamp,
            bid=float(q.bid_price),
            ask=float(q.ask_price),
            bid_size=float(q.bid_size),
            ask_size=float(q.ask_size),
        )

    async def close_position(self, symbol: str) -> OrderResult | None:
        try:
            result = self._trading_client.close_position(symbol)
            return OrderResult(
                broker_order_id=str(result.id) if hasattr(result, "id") else "",
                signal_id=UUID(int=0),
                symbol=symbol,
                side=Side.SELL,
                qty=0,
                status=OrderStatus.SUBMITTED,
            )
        except Exception as e:
            logger.error("broker.alpaca.close_position_failed", symbol=symbol, error=str(e))
            return None

    @staticmethod
    def _map_status(alpaca_status: str) -> OrderStatus:
        mapping = {
            "new": OrderStatus.SUBMITTED,
            "accepted": OrderStatus.SUBMITTED,
            "partially_filled": OrderStatus.PARTIAL,
            "filled": OrderStatus.FILLED,
            "canceled": OrderStatus.CANCELLED,
            "expired": OrderStatus.CANCELLED,
            "rejected": OrderStatus.REJECTED,
            "pending_new": OrderStatus.PENDING,
        }
        return mapping.get(alpaca_status, OrderStatus.PENDING)


def create_broker(broker_name: str = "alpaca") -> BaseBroker:
    """Factory function for broker adapters."""
    if broker_name == "alpaca":
        return AlpacaBroker()
    raise ValueError(f"Unknown broker: {broker_name}")
