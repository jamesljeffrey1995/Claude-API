"""
Multi-Agent Coordination Layer.

Specialised agents that debate and validate before any trade executes.
Each agent has a specific mandate and can veto trades.

Architecture:
- MarketAnalystAgent: reads market structure, identifies setups
- NewsAgent: sentiment from news/calendar (placeholder for real NLP feed)
- RiskOfficerAgent: independent risk assessment (supplements deterministic checks)
- SafetyAgent: final gate — catches edge cases the rule engine might miss
- PortfolioManagerAgent: portfolio-level context (correlation, exposure)
- Orchestrator: coordinates the debate, requires consensus
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import structlog

from config import get_settings
from core.models import MarketRegime, TradeSignal

logger = structlog.get_logger(__name__)


class AgentVerdict(Enum):
    APPROVE = "approve"
    REJECT = "reject"
    ABSTAIN = "abstain"


@dataclass
class AgentOpinion:
    agent_name: str
    verdict: AgentVerdict
    confidence: int  # 0-100
    reasoning: str
    adjustments: dict[str, Any] = field(default_factory=dict)


@dataclass
class DebateResult:
    approved: bool
    opinions: list[AgentOpinion]
    consensus_confidence: int
    veto_reasons: list[str]
    adjustments: dict[str, Any]


class BaseAgent:
    """Base class for all specialised agents."""

    name: str = "base"

    def __init__(self, claude_client: Any = None) -> None:
        self._client = claude_client
        self._settings = get_settings()

    async def evaluate(
        self,
        signal: TradeSignal,
        context: dict[str, Any],
    ) -> AgentOpinion:
        raise NotImplementedError


class MarketAnalystAgent(BaseAgent):
    """
    Analyses market structure and validates the AI signal's technical thesis.
    Checks if the setup is consistent with current market conditions.
    """

    name = "market_analyst"

    async def evaluate(self, signal: TradeSignal, context: dict[str, Any]) -> AgentOpinion:
        indicators = context.get("indicators", {})
        regime = context.get("regime", MarketRegime.UNKNOWN)

        issues: list[str] = []

        # Check trend alignment
        rsi = indicators.get("rsi_14")
        if rsi is not None:
            if signal.action.value == "BUY" and rsi > 75:
                issues.append(f"RSI overbought at {rsi:.0f} — buying into resistance")
            elif signal.action.value == "SELL" and rsi < 25:
                issues.append(f"RSI oversold at {rsi:.0f} — shorting into support")

        # Check regime consistency
        if regime == MarketRegime.CRISIS and signal.confidence < 85:
            issues.append("Crisis regime requires higher confidence for entry")

        # Volume check
        rel_vol = indicators.get("relative_volume", 1.0)
        if rel_vol < 0.5:
            issues.append(f"Low relative volume ({rel_vol:.1f}x) — thin market")

        if issues:
            return AgentOpinion(
                agent_name=self.name,
                verdict=AgentVerdict.REJECT if len(issues) > 1 else AgentVerdict.ABSTAIN,
                confidence=40,
                reasoning="; ".join(issues),
            )

        return AgentOpinion(
            agent_name=self.name,
            verdict=AgentVerdict.APPROVE,
            confidence=signal.confidence,
            reasoning="Technical setup confirmed — indicators aligned",
        )


class NewsAgent(BaseAgent):
    """
    Evaluates news sentiment context.
    In production, this would consume a real NLP news feed.
    Currently uses a placeholder that checks for high-impact events.
    """

    name = "news_sentiment"

    async def evaluate(self, signal: TradeSignal, context: dict[str, Any]) -> AgentOpinion:
        # Placeholder: in production, query a news API or sentiment feed
        pending_events = context.get("pending_events", [])
        sentiment_score = context.get("news_sentiment", 0)  # -100 to 100

        issues: list[str] = []

        if pending_events:
            issues.append(f"Pending events: {', '.join(pending_events[:3])}")
            if any("FOMC" in e or "CPI" in e or "NFP" in e for e in pending_events):
                return AgentOpinion(
                    agent_name=self.name,
                    verdict=AgentVerdict.REJECT,
                    confidence=90,
                    reasoning="High-impact macro event imminent — standing aside",
                )

        # Sentiment contra-signal check
        if signal.action.value == "BUY" and sentiment_score < -60:
            issues.append("Strong negative sentiment contradicts bullish thesis")
        elif signal.action.value == "SELL" and sentiment_score > 60:
            issues.append("Strong positive sentiment contradicts bearish thesis")

        if issues:
            return AgentOpinion(
                agent_name=self.name,
                verdict=AgentVerdict.ABSTAIN,
                confidence=50,
                reasoning="; ".join(issues),
            )

        return AgentOpinion(
            agent_name=self.name,
            verdict=AgentVerdict.APPROVE,
            confidence=70,
            reasoning="No adverse news signals detected",
        )


class RiskOfficerAgent(BaseAgent):
    """
    Independent AI-driven risk assessment.
    Supplements the deterministic RiskManager with qualitative checks.
    """

    name = "risk_officer"

    async def evaluate(self, signal: TradeSignal, context: dict[str, Any]) -> AgentOpinion:
        equity = context.get("portfolio_equity", 0)
        daily_pnl = context.get("daily_pnl", 0)
        open_positions = context.get("open_positions", [])
        issues: list[str] = []

        # Check if we're already overexposed to this symbol
        same_symbol = [p for p in open_positions if p.get("symbol") == signal.symbol]
        if same_symbol and signal.action.value in ("BUY", "SELL"):
            issues.append(f"Already have open position in {signal.symbol}")

        # Drawdown psychology check
        if equity > 0:
            dd_pct = abs(daily_pnl / equity * 100) if daily_pnl < 0 else 0
            if dd_pct > 1.5:
                issues.append(f"Already down {dd_pct:.1f}% today — tilt risk elevated")

        # Consecutive loss pattern from memory
        recent_losses = context.get("consecutive_losses", 0)
        if recent_losses >= 3:
            issues.append(f"{recent_losses} consecutive losses — reduce aggression")
            return AgentOpinion(
                agent_name=self.name,
                verdict=AgentVerdict.REJECT,
                confidence=85,
                reasoning="; ".join(issues),
                adjustments={"reduce_size_pct": 50},
            )

        if issues:
            return AgentOpinion(
                agent_name=self.name,
                verdict=AgentVerdict.ABSTAIN,
                confidence=60,
                reasoning="; ".join(issues),
                adjustments={"reduce_size_pct": 25} if len(issues) > 1 else {},
            )

        return AgentOpinion(
            agent_name=self.name,
            verdict=AgentVerdict.APPROVE,
            confidence=75,
            reasoning="Risk parameters within acceptable bounds",
        )


class SafetyAgent(BaseAgent):
    """
    Final safety gate. Hard-coded checks that cannot be overridden by AI.
    Catches edge cases: market hours, extreme spreads, system health.
    """

    name = "safety"

    async def evaluate(self, signal: TradeSignal, context: dict[str, Any]) -> AgentOpinion:
        issues: list[str] = []

        # Market hours check
        is_market_open = context.get("is_market_open", True)
        if not is_market_open:
            return AgentOpinion(
                agent_name=self.name,
                verdict=AgentVerdict.REJECT,
                confidence=100,
                reasoning="Market is closed — cannot execute",
            )

        # Spread check
        spread_pct = context.get("spread_pct", 0)
        if spread_pct > 0.5:  # 0.5% spread is very wide for liquid equities
            issues.append(f"Spread too wide: {spread_pct:.2f}%")

        # System health
        api_healthy = context.get("api_healthy", True)
        if not api_healthy:
            return AgentOpinion(
                agent_name=self.name,
                verdict=AgentVerdict.REJECT,
                confidence=100,
                reasoning="API health check failing — unsafe to trade",
            )

        # Circuit breaker
        circuit_tripped = context.get("circuit_breaker_tripped", False)
        if circuit_tripped:
            return AgentOpinion(
                agent_name=self.name,
                verdict=AgentVerdict.REJECT,
                confidence=100,
                reasoning="Circuit breaker is tripped — trading disabled",
            )

        if issues:
            return AgentOpinion(
                agent_name=self.name,
                verdict=AgentVerdict.REJECT,
                confidence=90,
                reasoning="; ".join(issues),
            )

        return AgentOpinion(
            agent_name=self.name,
            verdict=AgentVerdict.APPROVE,
            confidence=100,
            reasoning="All safety checks passed",
        )


class PortfolioManagerAgent(BaseAgent):
    """
    Portfolio-level context: correlation, sector exposure, diversification.
    """

    name = "portfolio_manager"

    async def evaluate(self, signal: TradeSignal, context: dict[str, Any]) -> AgentOpinion:
        open_positions = context.get("open_positions", [])
        sector_exposure = context.get("sector_exposure", {})
        issues: list[str] = []

        # Check portfolio concentration
        if len(open_positions) >= 8:
            issues.append(f"Portfolio has {len(open_positions)} open positions — consider reducing")

        # Sector concentration (if available)
        sector = context.get("symbol_sector", "unknown")
        if sector in sector_exposure and sector_exposure[sector] > 0.3:
            issues.append(
                f"Sector {sector} already at "
                f"{sector_exposure[sector]*100:.0f}% of portfolio"
            )

        # Correlation check (simplified)
        correlated = context.get("correlated_positions", [])
        if len(correlated) >= 2:
            issues.append(
                f"Correlated with {len(correlated)} existing positions: "
                f"{', '.join(correlated[:3])}"
            )

        if issues:
            return AgentOpinion(
                agent_name=self.name,
                verdict=AgentVerdict.ABSTAIN if len(issues) == 1 else AgentVerdict.REJECT,
                confidence=65,
                reasoning="; ".join(issues),
                adjustments={"reduce_size_pct": 30} if len(issues) > 1 else {},
            )

        return AgentOpinion(
            agent_name=self.name,
            verdict=AgentVerdict.APPROVE,
            confidence=75,
            reasoning="Portfolio exposure acceptable",
        )


class AgentOrchestrator:
    """
    Coordinates the multi-agent debate.

    Rules:
    - SafetyAgent REJECT = immediate veto (non-negotiable)
    - RiskOfficerAgent REJECT = veto
    - Two or more REJECT from other agents = veto
    - Consensus confidence = weighted average of approving agents
    - Size adjustments accumulate (most conservative wins)
    """

    def __init__(self, claude_client: Any = None) -> None:
        self._agents: list[BaseAgent] = [
            SafetyAgent(),
            RiskOfficerAgent(),
            MarketAnalystAgent(claude_client),
            NewsAgent(),
            PortfolioManagerAgent(),
        ]

    async def debate(
        self,
        signal: TradeSignal,
        context: dict[str, Any],
    ) -> DebateResult:
        """
        Run all agents and compile the consensus.
        """
        opinions: list[AgentOpinion] = []
        veto_reasons: list[str] = []
        adjustments: dict[str, Any] = {}

        for agent in self._agents:
            try:
                opinion = await agent.evaluate(signal, context)
                opinions.append(opinion)

                # Hard veto from Safety or Risk Officer
                if opinion.verdict == AgentVerdict.REJECT:
                    if agent.name in ("safety", "risk_officer"):
                        veto_reasons.append(f"[{agent.name}] {opinion.reasoning}")

                # Accumulate adjustments (most conservative)
                if opinion.adjustments:
                    for k, v in opinion.adjustments.items():
                        if k in adjustments:
                            adjustments[k] = max(adjustments[k], v)  # Take larger reduction
                        else:
                            adjustments[k] = v

            except Exception:
                logger.exception("orchestrator.agent_failed", agent=agent.name)
                # Agent failure = abstain (don't block but don't approve)
                opinions.append(AgentOpinion(
                    agent_name=agent.name,
                    verdict=AgentVerdict.ABSTAIN,
                    confidence=0,
                    reasoning="Agent evaluation failed — abstaining",
                ))

        # Determine consensus
        reject_count = sum(1 for o in opinions if o.verdict == AgentVerdict.REJECT)
        approve_count = sum(1 for o in opinions if o.verdict == AgentVerdict.APPROVE)

        # Hard veto
        if veto_reasons:
            approved = False
        # Soft veto: 2+ rejections from any agents
        elif reject_count >= 2:
            veto_reasons = [
                f"[{o.agent_name}] {o.reasoning}"
                for o in opinions if o.verdict == AgentVerdict.REJECT
            ]
            approved = False
        # Need at least 2 approvals
        elif approve_count < 2:
            veto_reasons = ["Insufficient consensus — fewer than 2 approvals"]
            approved = False
        else:
            approved = True

        # Compute consensus confidence (weighted avg of approving agents)
        approvers = [o for o in opinions if o.verdict == AgentVerdict.APPROVE]
        consensus_conf = (
            int(sum(o.confidence for o in approvers) / len(approvers))
            if approvers else 0
        )

        result = DebateResult(
            approved=approved,
            opinions=opinions,
            consensus_confidence=consensus_conf,
            veto_reasons=veto_reasons,
            adjustments=adjustments,
        )

        logger.info(
            "orchestrator.debate_complete",
            symbol=signal.symbol,
            approved=approved,
            consensus_confidence=consensus_conf,
            approve_count=approve_count,
            reject_count=reject_count,
            veto_reasons=veto_reasons or None,
        )

        return result
