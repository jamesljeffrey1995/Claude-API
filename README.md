# AI Trader — Deployment & Production Hardening Guide

## Quick Start (Paper Trading)

```bash
# 1. Clone and configure
cd ai-trader
cp .env.example .env
# Edit .env — set your Alpaca and Anthropic API keys

# 2. Start everything
chmod +x scripts/deploy.sh
./scripts/deploy.sh start

# 3. Verify
./scripts/deploy.sh health
# Dashboard: http://localhost:8000
# Grafana:   http://localhost:3000 (admin/admin)
```

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `ANTHROPIC_API_KEY` | Yes | Claude API key |
| `ALPACA_API_KEY` | Yes | Alpaca API key |
| `ALPACA_SECRET_KEY` | Yes | Alpaca secret key |
| `ALPACA_BASE_URL` | Yes | `https://paper-api.alpaca.markets` for paper |
| `TRADING_MODE` | Yes | `paper` (default) or `live` |
| `LIVE_TRADING_CONFIRMATION` | For live | Must be `true` to enable live trading |
| `DB_URL` | Auto | PostgreSQL connection string |
| `REDIS_URL` | Auto | Redis connection string |
| `WATCHLIST` | Yes | Comma-separated symbols: `AAPL,MSFT,TSLA` |
| `MAX_POSITIONS` | No | Maximum concurrent positions (default: 5) |
| `MAX_DAILY_DRAWDOWN_PCT` | No | Daily drawdown limit % (default: 3.0) |
| `MAX_POSITION_SIZE_PCT` | No | Max single position as % of equity (default: 5.0) |

## Architecture Overview

```
Market Data (Alpaca WS + REST)
    ↓
Bar Aggregation (multi-timeframe)
    ↓
Indicator Engine (RSI, MACD, VWAP, ATR, BBands, etc.)
    ↓
AI Decision Engine (Claude API → strict JSON signals)
    ↓
Multi-Agent Debate (Safety → Risk → Analyst → News → Portfolio)
    ↓
Risk Management (deterministic gate — AI cannot bypass)
    ↓
Execution Engine (bracket orders, retry, logging)
    ↓
Broker (Alpaca) ← → PostgreSQL + Redis Event Bus
    ↓
Dashboard + Prometheus + Grafana
```

## Safety Architecture

The system enforces multiple layers of protection:

1. **Paper-by-default** — `TRADING_MODE=paper` unless explicitly changed
2. **Dual flag for live** — Both `TRADING_MODE=live` AND `LIVE_TRADING_CONFIRMATION=true` required
3. **Circuit breaker** — Trips on consecutive losses, daily drawdown, API errors; requires manual reset
4. **Multi-agent veto** — Safety Agent and Risk Officer can independently block trades
5. **Deterministic risk gate** — Every trade must pass confidence, R:R, exposure, and position-size checks
6. **Kill switch** — `/api/kill-switch` closes all positions and trips the breaker immediately
7. **Session restrictions** — Trading only during market hours (configurable)

## Production Hardening Checklist

### Infrastructure

- [ ] Deploy on dedicated VPS with ≥4GB RAM, 2 vCPU (Hetzner CX22, AWS t3.medium, etc.)
- [ ] Use private network between services (no public DB/Redis ports)
- [ ] Enable Docker restart policies (already `unless-stopped`)
- [ ] Set up log rotation (`/etc/logrotate.d/ai-trader`)
- [ ] Mount persistent volumes on reliable storage (SSD)
- [ ] Configure OS-level swap (2GB) as safety net
- [ ] Enable `unattended-upgrades` for security patches
- [ ] Set up UFW/iptables — expose only ports 8000, 3000, 9091

### Database

- [ ] Change default PostgreSQL password in `.env`
- [ ] Enable `pg_stat_statements` for query monitoring
- [ ] Configure `max_connections` appropriately (default 100 is fine)
- [ ] Set up automated daily pg_dump backups to object storage
- [ ] Add indexes on `trades.timestamp`, `signals.timestamp`, `trades.symbol`
- [ ] Enable WAL archiving for point-in-time recovery

### Redis

- [ ] Set `maxmemory` and `maxmemory-policy allkeys-lru`
- [ ] Enable AOF persistence (`appendonly yes`)
- [ ] Bind to private network only

### Security

- [ ] Never commit `.env` to version control
- [ ] Use Docker secrets or Vault for production credentials
- [ ] Run the application container as non-root (already configured in Dockerfile)
- [ ] Enable HTTPS with a reverse proxy (nginx + Let's Encrypt)
- [ ] Add basic auth or API key to the dashboard endpoints
- [ ] Restrict `/api/kill-switch` and `/api/circuit-breaker/reset` to authenticated admins
- [ ] Audit all outbound network connections

### Monitoring & Alerting

- [ ] Configure Telegram/Discord webhook in `.env` for trade alerts
- [ ] Set up Grafana alerting rules:
  - Circuit breaker tripped → immediate alert
  - Daily drawdown > 2% → warning
  - AI decision latency > 10s → warning
  - No trades in 2 hours during market hours → info
  - Container restart → critical
- [ ] Configure Prometheus retention (default 15d; adjust for storage)
- [ ] Set up external uptime monitoring (UptimeRobot, Healthchecks.io)
- [ ] Forward structured logs to a log aggregator (Loki, ELK, or Datadog)

### Application

- [ ] Run the full test suite: `./scripts/deploy.sh test`
- [ ] Paper trade for minimum 2 weeks before considering live
- [ ] Review AI reasoning logs daily during paper trading
- [ ] Backtest strategies on 6+ months of data before deployment
- [ ] Validate position sizing against your actual account equity
- [ ] Set conservative initial limits: max 3 positions, 2% daily drawdown
- [ ] Review and tune the multi-agent debate thresholds

### Going Live (When Ready)

1. Paper trade for ≥ 2 weeks with consistent results
2. Review all trade logs and AI reasoning patterns
3. Run backtest with current configuration
4. Set conservative limits (reduce max positions, tighten drawdown)
5. Change `.env`:
   ```
   TRADING_MODE=live
   LIVE_TRADING_CONFIRMATION=true
   ```
6. Start with minimal capital allocation
7. Monitor first live session in real-time
8. Scale gradually over 2-4 weeks

### CI/CD (GitLab / GitHub Actions)

```yaml
# Example GitLab CI
stages:
  - test
  - build
  - deploy

test:
  stage: test
  image: python:3.11
  script:
    - pip install -e ".[dev]"
    - pytest tests/ -v

build:
  stage: build
  script:
    - docker build -t ai-trader:$CI_COMMIT_SHA .
    - docker push registry.example.com/ai-trader:$CI_COMMIT_SHA

deploy:
  stage: deploy
  when: manual
  script:
    - ssh deploy@server "cd /opt/ai-trader && git pull && docker compose up -d --build"
```

## Operational Runbook

### Circuit Breaker Tripped

1. Check Grafana/logs for the trigger cause
2. Review recent trades for unusual patterns
3. If market conditions are abnormal → wait for normalisation
4. If it was a streak of small losses → review AI reasoning, reset:
   ```bash
   ./scripts/deploy.sh reset-circuit
   ```

### Emergency Shutdown

```bash
./scripts/deploy.sh kill-switch
# or via API:
curl -X POST http://localhost:8000/api/kill-switch
```

### Database Recovery

```bash
# Restore from backup
pg_restore -U trader -d ai_trader backup.dump

# Or recreate tables
./scripts/deploy.sh db-migrate
```

## File Structure

```
ai-trader/
├── main.py                     # Orchestrator — wires everything
├── pyproject.toml              # Dependencies
├── Dockerfile
├── docker-compose.yml
├── .env.example
├── config/
│   └── settings.py             # Pydantic settings + validation
├── core/
│   ├── models.py               # Domain models (Bar, Signal, Order, etc.)
│   ├── event_bus.py            # Redis pub/sub event bus
│   └── logging.py              # Structured logging (structlog)
├── market_data/
│   └── engine.py               # Bar aggregation, WS handler, snapshots
├── indicators/
│   └── engine.py               # TA: RSI, MACD, VWAP, ATR, BBands, etc.
├── ai_engine/
│   └── decision_engine.py      # Claude API integration, JSON parsing
├── risk/
│   └── risk_manager.py         # Circuit breaker + deterministic risk gate
├── execution/
│   └── engine.py               # Order submission, bracket orders, logging
├── brokers/
│   └── base.py                 # BaseBroker ABC + AlpacaBroker
├── agents/
│   └── orchestrator.py         # Multi-agent debate (5 agents)
├── memory/
│   └── agent_memory.py         # Trade journal, regime memory, analytics
├── backtesting/
│   └── engine.py               # Event-driven backtester + metrics
├── strategies/
│   └── vwap_reclaim.py         # Example: VWAP Reclaim + ORB strategies
├── api/
│   └── app.py                  # FastAPI endpoints + WebSocket
├── dashboard/
│   └── app.jsx                 # React trading dashboard
├── monitoring/
│   └── metrics.py              # Prometheus metrics + alert dispatcher
├── db/
│   ├── database.py             # SQLAlchemy models + async engine
│   └── migrate.py              # Migration runner
├── tests/
│   └── test_core.py            # Unit tests (indicators, risk, models)
├── scripts/
│   └── deploy.sh               # Deployment helper commands
└── infra/
    ├── prometheus.yml           # Prometheus scrape config
    ├── grafana-dashboard.json   # Pre-built Grafana dashboard
    ├── grafana-dashboards.yml   # Dashboard provisioning
    └── grafana-datasources.yml  # Datasource provisioning
```

## Future Improvements

- **WebSocket live feed** — Wire AlpacaWebSocketHandler into the main loop for tick-level data
- **Additional brokers** — Interactive Brokers (via ib_insync), Binance for crypto
- **News NLP agent** — Real-time news feed with sentiment analysis (Benzinga, NewsAPI)
- **Walk-forward optimisation** — Automated strategy parameter tuning via backtester
- **Monte Carlo simulation** — Statistical edge validation
- **Alembic migrations** — Replace simple `create_all` with versioned migrations
- **Multi-strategy rotation** — Deploy multiple strategies with regime-based allocation
- **Options integration** — Hedging with protective puts during high-volatility regimes
