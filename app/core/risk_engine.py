"""Binary GO / NO-GO gate and Freeze Risk tagging."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from app.config import (
    FUNDING_WARN_APR,
    LIQ_BUFFER_MULT,
    MAX_LP_ALLOCATION,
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

    alloc = (
        trade.lp_capital_usd / portfolio.total_portfolio_usd
        if portfolio.total_portfolio_usd > 0
        else 0.0
    )
    if alloc > MAX_LP_ALLOCATION + 1e-9:
        violations.append(
            f"LP allocation {alloc * 100:.1f}% > {MAX_LP_ALLOCATION * 100:.0f}%"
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


def max_allowed_usd(portfolio: PortfolioState) -> float:
    total = portfolio.total_portfolio_usd
    if total <= 0:
        return 0.0
    by_risk = total * MAX_RISK_PER_TRADE
    by_alloc = total * MAX_LP_ALLOCATION
    by_heat = max(0.0, (MAX_PORTFOLIO_HEAT - portfolio.existing_heat) * total)
    free_floor = total * MIN_FREE_CASH_RATIO
    by_cash = max(0.0, portfolio.free_cash_usd - free_floor)
    return max(0.0, min(by_risk, by_alloc, by_heat, by_cash))


def continuous_alpha_score(p: dict[str, Any], hedge: dict[str, Any], meta: dict[str, Any]) -> float:
    """Logarithmic alpha 0.0–99.9. Never saturates at 100."""
    real = float(p.get("real_fee_apr") if p.get("real_fee_apr") is not None else p.get("fee_apr") or 0)
    reward = float(p.get("reward_apr") or 0)
    blended = max(0.0, real + 0.65 * reward)
    organic = min(28.0, math.log1p(blended) * 7.2)
    tvl = float(p.get("tvl_usd") or 0)
    vol = float(p.get("vol_24h_usd") or 0)
    vol_tvl = vol / tvl if tvl > 0 else 0.0
    if 1.0 <= vol_tvl <= 10.0:
        organic += 12.0 * (1.0 - abs(vol_tvl - 5.5) / 6.0)
    elif vol_tvl > 0:
        organic += 3.0
    organic = min(40.0, organic)

    tx = int(p.get("tx_24h") or 0)
    gem = 6.0
    if 60_000 <= tvl <= 650_000 and tx >= 40:
        gem = 28.0
    elif 50_000 <= tvl <= 850_000:
        gem = 18.0
    if tvl > 1_500_000:
        gem = max(0.0, gem - 14.0)
    gem = min(30.0, gem)

    safety = 0.0
    if p.get("token0_verified") and p.get("token1_verified"):
        safety += 8.0
    if p.get("contract_verified") or p.get("pool_address"):
        safety += 4.0
    buys = float(p.get("buys_24h") or 0)
    sells = float(p.get("sells_24h") or 0)
    if buys + sells > 0:
        ratio = buys / (buys + sells)
        if 0.35 <= ratio <= 0.65:
            safety += 4.0
    if not p.get("wash_trade_flag"):
        safety += 4.0
    safety = min(20.0, safety)

    bonus = 0.0
    if hedge.get("hedgeable"):
        funding = float(hedge.get("funding_apr") or 0)
        bonus = 6.0 if funding >= 0 else max(0.0, 4.0 + funding / 10.0)
        bonus = min(9.9, bonus)

    score = organic + gem + safety + bonus
    if meta.get("trap_risk"):
        score *= 0.45
    if meta.get("unverified_token_risk"):
        score -= 8.0
    if meta.get("freeze_risk"):
        score -= 4.0
    if p.get("unverified_gauge"):
        score = min(score, 45.0)
    score = max(0.0, min(99.9, score))
    return round(score, 1)


def is_hidden_gem_pool(p: dict[str, Any], trap: bool) -> bool:
    tvl = float(p.get("tvl_usd") or 0)
    real = float(p.get("real_fee_apr") or 0)
    total = float(p.get("total_real_apr") if p.get("total_real_apr") is not None else (real + float(p.get("reward_apr") or 0)))
    vol = float(p.get("vol_24h_usd") or 0)
    vol_tvl = vol / tvl if tvl > 0 else 0.0
    verified = not p.get("unverified_gauge")
    return (
        verified
        and not trap
        and not p.get("wash_trade_flag")
        and 50_000 <= tvl <= 850_000
        and total >= 25.0
        and (vol_tvl >= 0.8 or real >= 25.0)
    )