"""Binary GO / NO-GO gate and Freeze Risk tagging."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.config import (
    FUNDING_WARN_APR,
    LIQ_BUFFER_MULT,
    MAX_OPEN_POSITIONS,
    MAX_PORTFOLIO_HEAT,
    MAX_RISK_PER_TRADE,
    MIN_FREE_CASH_RATIO,
    is_freeze_stable,
)


@dataclass
class PortfolioState:
    total_portfolio_usd: float
    existing_heat: float
    open_position_count: int
    free_cash_usd: float


@dataclass
class TradeProposal:
    lp_capital_usd: float
    perp_margin_usd: float
    trade_risk_pct: float
    unhedged_exempt_usd: float
    short_liquidation_price: float
    p_b: float
    pool_token0: str
    pool_token1: str
    funding_apr: float


@dataclass
class RiskVerdict:
    decision: str
    violations: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    freeze_risk: bool = False


def unverified_token_risk(
    token0_verified: bool | None,
    token1_verified: bool | None,
    token0: str = "",
    token1: str = "",
) -> tuple[bool, list[str]]:
    """True when either on-chain token lacks CoinGecko verification."""
    reasons: list[str] = []
    v0 = token0_verified if token0_verified is not None else True
    v1 = token1_verified if token1_verified is not None else True
    if token0 and not v0:
        reasons.append(f"Unverified token {token0}")
    if token1 and not v1:
        reasons.append(f"Unverified token {token1}")
    return bool(reasons), reasons


def freeze_risk_tags(token0: str, token1: str) -> tuple[bool, list[str]]:
    tags: list[str] = []
    if is_freeze_stable(token0):
        tags.append(f"[FREEZE RISK] {token0}")
    if is_freeze_stable(token1):
        tags.append(f"[FREEZE RISK] {token1}")
    return bool(tags), tags


def evaluate_go_no_go(
    portfolio: PortfolioState,
    trade: TradeProposal,
) -> RiskVerdict:
    violations: list[str] = []
    warnings: list[str] = []

    fr, fr_tags = freeze_risk_tags(trade.pool_token0, trade.pool_token1)
    if fr:
        warnings.extend(fr_tags)

    if trade.funding_apr < FUNDING_WARN_APR:
        warnings.append(
            f"Severe negative funding: {trade.funding_apr:.1f}% APR (short pays)"
        )

    if trade.trade_risk_pct > MAX_RISK_PER_TRADE + 1e-9:
        violations.append(
            f"Max risk per trade {trade.trade_risk_pct * 100:.2f}% > {MAX_RISK_PER_TRADE * 100:.1f}%"
        )

    exempt_risk = (
        trade.unhedged_exempt_usd / portfolio.total_portfolio_usd
        if portfolio.total_portfolio_usd > 0
        else 0.0
    )
    new_heat = portfolio.existing_heat + trade.trade_risk_pct + exempt_risk
    if new_heat > MAX_PORTFOLIO_HEAT + 1e-9:
        violations.append(
            f"Portfolio heat {new_heat * 100:.2f}% > {MAX_PORTFOLIO_HEAT * 100:.1f}%"
        )

    if portfolio.open_position_count >= MAX_OPEN_POSITIONS:
        violations.append(
            f"Open positions {portfolio.open_position_count} >= max {MAX_OPEN_POSITIONS}"
        )

    after_deploy = trade.lp_capital_usd + trade.perp_margin_usd
    free_after = portfolio.free_cash_usd - after_deploy
    free_ratio = (
        free_after / portfolio.total_portfolio_usd
        if portfolio.total_portfolio_usd > 0
        else 0.0
    )
    if free_ratio < MIN_FREE_CASH_RATIO - 1e-9:
        violations.append(
            f"Free cash ratio after deploy {free_ratio * 100:.1f}% < {MIN_FREE_CASH_RATIO * 100:.1f}%"
        )

    min_liq = trade.p_b * LIQ_BUFFER_MULT
    if trade.short_liquidation_price <= min_liq:
        violations.append(
            f"Short liq {trade.short_liquidation_price:.4f} must be > P_b*1.15 ({min_liq:.4f})"
        )

    decision = "NO-GO" if violations else "GO"
    return RiskVerdict(
        decision=decision,
        violations=violations,
        warnings=warnings,
        freeze_risk=fr,
    )