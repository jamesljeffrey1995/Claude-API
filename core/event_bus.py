"""
Async event bus backed by Redis pub/sub.

Every module publishes and subscribes to typed events.  This keeps modules
decoupled: the market data engine doesn't import the AI engine, etc.
"""
from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from typing import Any, Callable, Coroutine

import redis.asyncio as aioredis
import structlog

from config import get_settings

logger = structlog.get_logger(__name__)

# Type alias for async event handlers
Handler = Callable[[dict[str, Any]], Coroutine[Any, Any, None]]


class EventBus:
    """Redis-backed async event bus with local fan-out."""

    # Well-known channels
    MARKET_DATA = "events:market_data"
    INDICATOR_UPDATE = "events:indicators"
    TRADE_SIGNAL = "events:trade_signal"
    RISK_CHECK = "events:risk_check"
    ORDER_UPDATE = "events:order_update"
    POSITION_UPDATE = "events:position_update"
    SYSTEM_ALERT = "events:system_alert"
    AGENT_MESSAGE = "events:agent_message"
    CIRCUIT_BREAKER = "events:circuit_breaker"
    SYSTEM_HEALTH = "events:system_health"

    def __init__(self) -> None:
        self._redis: aioredis.Redis | None = None
        self._pubsub: aioredis.client.PubSub | None = None
        self._handlers: dict[str, list[Handler]] = defaultdict(list)
        self._listen_task: asyncio.Task | None = None

    async def connect(self) -> None:
        settings = get_settings()
        self._redis = aioredis.from_url(
            settings.redis_url,
            decode_responses=True,
            max_connections=20,
        )
        self._pubsub = self._redis.pubsub()
        logger.info("event_bus.connected", url=settings.redis_url)

    async def start_listening(self) -> None:
        """Start the Redis listener unconditionally; channels are subscribed dynamically."""
        if self._pubsub is None:
            raise RuntimeError("EventBus not connected")
        # Subscribe to any channels already registered
        if self._handlers:
            await self._pubsub.subscribe(*self._handlers.keys())
        self._listen_task = asyncio.create_task(self._listener_loop())
        logger.info("event_bus.listening_started")

    async def _listener_loop(self) -> None:
        assert self._pubsub is not None
        try:
            async for msg in self._pubsub.listen():
                if msg["type"] != "message":
                    continue
                channel = msg["channel"]
                try:
                    data = json.loads(msg["data"])
                except (json.JSONDecodeError, TypeError):
                    data = {"raw": msg["data"]}
                for handler in self._handlers.get(channel, []):
                    try:
                        await handler(data)
                    except Exception:
                        logger.exception(
                            "event_bus.handler_error",
                            channel=channel,
                            handler=handler.__qualname__,
                        )
        except asyncio.CancelledError:
            logger.info("event_bus.listener_stopped")

    def subscribe(self, channel: str, handler: Handler) -> None:
        is_new_channel = channel not in self._handlers
        self._handlers[channel].append(handler)
        # If the listener is already running, subscribe the new channel to Redis now
        if is_new_channel and self._pubsub is not None and self._listen_task is not None and not self._listen_task.done():
            asyncio.ensure_future(self._pubsub.subscribe(channel))

    def unsubscribe(self, channel: str, handler: Handler) -> None:
        if channel not in self._handlers:
            return
        try:
            self._handlers[channel].remove(handler)
        except ValueError:
            pass
        if not self._handlers[channel]:
            del self._handlers[channel]
            if self._pubsub is not None:
                asyncio.ensure_future(self._pubsub.unsubscribe(channel))

    async def publish(self, channel: str, data: dict[str, Any]) -> None:
        if self._redis is None:
            raise RuntimeError("EventBus not connected")
        await self._redis.publish(channel, json.dumps(data, default=str))

    # ── Redis state helpers (for caching market snapshots, etc.) ──────────

    async def set_state(self, key: str, value: Any, ttl: int = 300) -> None:
        if self._redis:
            await self._redis.set(key, json.dumps(value, default=str), ex=ttl)

    async def get_state(self, key: str) -> Any:
        if self._redis:
            raw = await self._redis.get(key)
            return json.loads(raw) if raw else None
        return None

    async def close(self) -> None:
        if self._listen_task:
            self._listen_task.cancel()
        if self._pubsub:
            await self._pubsub.unsubscribe()
            await self._pubsub.close()
        if self._redis:
            await self._redis.close()
        logger.info("event_bus.closed")


# Singleton — imported everywhere
event_bus = EventBus()
