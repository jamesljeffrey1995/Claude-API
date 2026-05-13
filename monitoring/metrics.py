"""
Monitoring & Alerting.

Prometheus metrics, health checks, and optional Telegram/Discord alerts.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import structlog
from prometheus_client import Counter, Gauge, Histogram, Info, start_http_server

from config import get_settings

logger = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Prometheus metrics
# ---------------------------------------------------------------------------

TRADE_COUNTER = Counter(
    "ai_trader_trades_total",
    "Total trades executed",
    ["symbol", "side", "action"],
)

SIGNAL_COUNTER = Counter(
    "ai_trader_signals_total",
    "Total AI signals generated",
    ["symbol", "action", "approved"],
)

PNL_GAUGE = Gauge(
    "ai_trader_daily_pnl",
    "Daily PnL in USD",
)

EQUITY_GAUGE = Gauge(
    "ai_trader_equity",
    "Current portfolio equity",
)

POSITION_GAUGE = Gauge(
    "ai_trader_open_positions",
    "Number of open positions",
)

CIRCUIT_BREAKER_GAUGE = Gauge(
    "ai_trader_circuit_breaker",
    "Circuit breaker status (1=tripped, 0=ok)",
)

AI_LATENCY = Histogram(
    "ai_trader_ai_latency_seconds",
    "Claude API call latency",
    buckets=[0.5, 1, 2, 3, 5, 10, 30],
)

ORDER_LATENCY = Histogram(
    "ai_trader_order_latency_ms",
    "Order submission latency in ms",
    buckets=[50, 100, 200, 500, 1000, 2000, 5000],
)

SYSTEM_INFO = Info(
    "ai_trader_system",
    "System configuration info",
)


def start_metrics_server(port: int = 9090) -> None:
    """Start Prometheus metrics HTTP server."""
    start_http_server(port)
    settings = get_settings()
    SYSTEM_INFO.info({
        "trading_mode": settings.trading_mode.value,
        "broker": settings.broker,
    })
    logger.info("monitoring.metrics_server_started", port=port)


def record_trade(symbol: str, side: str, action: str) -> None:
    TRADE_COUNTER.labels(symbol=symbol, side=side, action=action).inc()


def record_signal(symbol: str, action: str, approved: bool) -> None:
    SIGNAL_COUNTER.labels(symbol=symbol, action=action, approved=str(approved)).inc()


def update_pnl(pnl: float) -> None:
    PNL_GAUGE.set(pnl)


def update_equity(equity: float) -> None:
    EQUITY_GAUGE.set(equity)


def update_positions(count: int) -> None:
    POSITION_GAUGE.set(count)


def update_circuit_breaker(tripped: bool) -> None:
    CIRCUIT_BREAKER_GAUGE.set(1 if tripped else 0)


# ---------------------------------------------------------------------------
# Alert dispatcher (Telegram / Discord / generic webhook)
# ---------------------------------------------------------------------------

class AlertDispatcher:
    """
    Sends alerts via Telegram, Discord, or generic webhook.
    """

    def __init__(self) -> None:
        self._settings = get_settings()

    async def send_alert(self, title: str, message: str, level: str = "info") -> None:
        """Dispatch alert to configured channels."""
        tasks = []

        if self._settings.telegram_bot_token and self._settings.telegram_chat_id:
            tasks.append(self._send_telegram(title, message, level))

        if self._settings.discord_webhook_url:
            tasks.append(self._send_discord(title, message, level))

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _send_telegram(self, title: str, message: str, level: str) -> None:
        """Send via Telegram Bot API."""
        try:
            import httpx

            emoji = {"info": "ℹ️", "warning": "⚠️", "critical": "🚨"}.get(level, "📊")
            text = f"{emoji} *{title}*\n{message}"

            url = (
                f"https://api.telegram.org/bot{self._settings.telegram_bot_token}"
                f"/sendMessage"
            )
            async with httpx.AsyncClient() as client:
                await client.post(url, json={
                    "chat_id": self._settings.telegram_chat_id,
                    "text": text,
                    "parse_mode": "Markdown",
                })
        except Exception:
            logger.exception("alert.telegram_failed")

    async def _send_discord(self, title: str, message: str, level: str) -> None:
        """Send via Discord webhook."""
        try:
            import httpx

            color = {"info": 3447003, "warning": 16776960, "critical": 15158332}.get(level, 3447003)

            async with httpx.AsyncClient() as client:
                await client.post(
                    self._settings.discord_webhook_url,
                    json={
                        "embeds": [{
                            "title": title,
                            "description": message,
                            "color": color,
                        }]
                    },
                )
        except Exception:
            logger.exception("alert.discord_failed")


# Singleton
alert_dispatcher = AlertDispatcher()
