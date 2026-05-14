#!/usr/bin/env bash
# ─────────────────────────────────────────────────
# AI Trader — Deployment helper scripts
# ─────────────────────────────────────────────────
set -euo pipefail

COMPOSE="docker compose"
PROJECT="ai-trader"

# ── Colours ──
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
info()  { echo -e "${GREEN}[INFO]${NC}  $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC}  $*"; }
error() { echo -e "${RED}[ERR]${NC}   $*"; }

# ── Pre-flight checks ──
preflight() {
    info "Running pre-flight checks..."

    if ! command -v docker &>/dev/null; then
        error "Docker not found. Install: https://docs.docker.com/get-docker/"
        exit 1
    fi

    if [ ! -f .env ]; then
        warn ".env file not found — copying from .env.example"
        cp .env.example .env
        warn ">>> Edit .env with your API keys before starting! <<<"
        exit 1
    fi

    # Validate critical env vars
    source .env
    if [ -z "${ALPACA_API_KEY:-}" ] || [ "${ALPACA_API_KEY}" = "your-alpaca-api-key" ]; then
        error "ALPACA_API_KEY not configured in .env"
        exit 1
    fi
    if [ -z "${ANTHROPIC_API_KEY:-}" ] || [ "${ANTHROPIC_API_KEY}" = "your-anthropic-api-key" ]; then
        error "ANTHROPIC_API_KEY not configured in .env"
        exit 1
    fi

    info "Pre-flight checks passed ✓"
}

# ── Commands ──
cmd_start() {
    preflight
    info "Starting AI Trader (${TRADING_MODE:-paper} mode)..."
    $COMPOSE up -d --build
    sleep 3
    cmd_health
    info "Dashboard: http://localhost:8000"
    info "Prometheus: http://localhost:9090"
    info "Grafana: http://localhost:3000 (admin/admin)"
}

cmd_stop() {
    info "Stopping AI Trader..."
    $COMPOSE down
    info "All services stopped."
}

cmd_restart() {
    cmd_stop
    cmd_start
}

cmd_logs() {
    local service="${1:-ai-trader}"
    $COMPOSE logs -f --tail=100 "$service"
}

cmd_health() {
    info "Checking service health..."
    local url="http://localhost:8000/health"
    local max_attempts=10
    local attempt=1

    while [ $attempt -le $max_attempts ]; do
        if response=$(curl -sf "$url" 2>/dev/null); then
            info "API health: $response"
            break
        fi
        warn "Attempt $attempt/$max_attempts — waiting for API..."
        sleep 2
        ((attempt++))
    done

    if [ $attempt -gt $max_attempts ]; then
        error "API did not respond after $max_attempts attempts"
        $COMPOSE ps
        exit 1
    fi

    # Check dependent services
    for svc in postgres redis; do
        if $COMPOSE ps "$svc" | grep -q "Up"; then
            info "$svc: running ✓"
        else
            warn "$svc: NOT running"
        fi
    done
}

cmd_status() {
    $COMPOSE ps
    echo ""
    info "API status:"
    curl -sf http://localhost:8000/api/status 2>/dev/null | python3 -m json.tool || warn "API unreachable"
}

cmd_kill_switch() {
    warn "ACTIVATING KILL SWITCH — closing all positions and tripping circuit breaker"
    read -p "Are you sure? (yes/no): " confirm
    if [ "$confirm" = "yes" ]; then
        ADMIN_KEY="${ADMIN_API_KEY:-$(grep -E '^ADMIN_API_KEY=' .env 2>/dev/null | cut -d= -f2-)}"
        curl -sf -X POST http://localhost:8000/api/kill-switch \
            -H "Content-Type: application/json" \
            ${ADMIN_KEY:+-H "X-Admin-Key: $ADMIN_KEY"} \
            -d '{"confirm":true}' | python3 -m json.tool
        info "Kill switch activated."
    else
        info "Cancelled."
    fi
}

cmd_reset_circuit() {
    info "Resetting circuit breaker..."
    ADMIN_KEY="${ADMIN_API_KEY:-$(grep -E '^ADMIN_API_KEY=' .env 2>/dev/null | cut -d= -f2-)}"
    curl -sf -X POST http://localhost:8000/api/circuit-breaker/reset \
        -H "Content-Type: application/json" \
        ${ADMIN_KEY:+-H "X-Admin-Key: $ADMIN_KEY"} \
        -d '{"confirm":true}' | python3 -m json.tool
    info "Circuit breaker reset."
}

cmd_paper() {
    info "Ensuring paper trading mode..."
    sed -i 's/^TRADING_MODE=.*/TRADING_MODE=paper/' .env
    sed -i 's/^LIVE_TRADING_CONFIRMATION=.*/LIVE_TRADING_CONFIRMATION=false/' .env
    cmd_restart
}

cmd_db_migrate() {
    info "Running database migrations..."
    $COMPOSE exec ai-trader python -m db.migrate
    info "Migrations complete."
}

cmd_test() {
    info "Running test suite..."
    $COMPOSE exec ai-trader python -m pytest tests/ -v --tb=short
}

cmd_clean() {
    warn "This will remove ALL containers, volumes, and data."
    read -p "Are you sure? (yes/no): " confirm
    if [ "$confirm" = "yes" ]; then
        $COMPOSE down -v --remove-orphans
        info "Clean complete."
    fi
}

# ── Usage ──
cmd_help() {
    cat <<EOF

  AI Trader — Deployment Commands

  Usage: ./scripts/deploy.sh <command>

  Commands:
    start           Build and start all services
    stop            Stop all services
    restart         Stop + start
    logs [service]  Tail logs (default: ai-trader)
    health          Check API and service health
    status          Show container status + API status
    kill-switch     Emergency: close all positions
    reset-circuit   Reset the circuit breaker
    paper           Force paper trading mode and restart
    db-migrate      Run database migrations
    test            Run the test suite
    clean           Remove all containers and data
    help            Show this message

EOF
}

# ── Dispatch ──
case "${1:-help}" in
    start)         cmd_start ;;
    stop)          cmd_stop ;;
    restart)       cmd_restart ;;
    logs)          cmd_logs "${2:-}" ;;
    health)        cmd_health ;;
    status)        cmd_status ;;
    kill-switch)   cmd_kill_switch ;;
    reset-circuit) cmd_reset_circuit ;;
    paper)         cmd_paper ;;
    db-migrate)    cmd_db_migrate ;;
    test)          cmd_test ;;
    clean)         cmd_clean ;;
    help|*)        cmd_help ;;
esac
