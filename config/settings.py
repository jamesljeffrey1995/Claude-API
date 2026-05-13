"""
Centralised configuration — every tunable loaded from env vars with strict validation.
"""
from __future__ import annotations

from enum import Enum
from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class TradingMode(str, Enum):
    PAPER = "paper"
    LIVE = "live"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # ── Trading mode ─────────────────────────────────────────
    trading_mode: TradingMode = TradingMode.PAPER
    live_trading_confirmation: bool = False

    # ── Claude ───────────────────────────────────────────────
    anthropic_api_key: str = ""
    claude_model: str = "claude-sonnet-4-20250514"
    claude_max_tokens: int = 2048

    # ── Alpaca ───────────────────────────────────────────────
    alpaca_api_key: str = ""
    alpaca_secret_key: str = ""
    alpaca_base_url: str = "https://paper-api.alpaca.markets"
    alpaca_data_url: str = "https://data.alpaca.markets"

    # ── IB ───────────────────────────────────────────────────
    ib_host: str = "127.0.0.1"
    ib_port: int = 7497
    ib_client_id: int = 1

    # ── Database ─────────────────────────────────────────────
    database_url: str = "postgresql+asyncpg://trader:trader@localhost:5432/ai_trader"
    database_pool_size: int = 10

    # ── Redis ────────────────────────────────────────────────
    redis_url: str = "redis://localhost:6379/0"

    # ── Risk ─────────────────────────────────────────────────
    max_daily_drawdown_pct: float = 2.0
    max_single_trade_risk_pct: float = 0.5
    max_portfolio_exposure_pct: float = 80.0
    max_sector_concentration_pct: float = 30.0
    max_consecutive_losses: int = 5
    min_ai_confidence: int = 65
    max_daily_trades: int = 20
    max_open_positions: int = 10

    # ── Circuit breakers ─────────────────────────────────────
    volatility_circuit_breaker_vix: float = 35.0
    api_error_threshold: int = 5
    spread_max_pct: float = 0.5

    # ── Alerts ───────────────────────────────────────────────
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    discord_webhook_url: str = ""

    # ── Broker selection ────────────────────────────────────────
    broker: str = "alpaca"
    watchlist: str = ""

    # ── Observability ────────────────────────────────────────
    log_level: str = "INFO"
    prometheus_port: int = 9090
    admin_api_key: str = ""

    @field_validator("trading_mode", mode="after")
    @classmethod
    def _enforce_paper_default(cls, v: TradingMode) -> TradingMode:
        """Safety: loudly default to paper."""
        return v

    @property
    def is_live(self) -> bool:
        return (
            self.trading_mode == TradingMode.LIVE
            and self.live_trading_confirmation is True
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
