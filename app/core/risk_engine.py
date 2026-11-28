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


_MAJOR = frozenset(
    {"ETH", "WETH", "BTC", "WBTC", "SOL", "WSOL", "HYPE", "WHYPE", "AVAX", "WAVAX", "BNB", "WBNB"}
)


def _sym(p: dict[str, Any], key: str) -> str:
    return str(p.get(key) or "").upper().replace(".", "")


def est_fee_usd_day(p: dict[str, Any]) -> float:
    """Dollars of LP swap fees the pool paid yesterday, from TVL × real fee APR."""
    tvl = float(p.get("tvl_usd") or 0)
    real = float(p.get("real_fee_apr") if p.get("real_fee_apr") is not None else p.get("fee_apr") or 0)
    return tvl * max(0.0, real) / 100.0 / 365.0


def continuous_alpha_score(p: dict[str, Any], hedge: dict[str, Any], meta: dict[str, Any]) -> float:
    """Rank by real fee dollars and sustainable volume. Caps at 99.9."""
    real = float(p.get("real_fee_apr") if p.get("real_fee_apr") is not None else p.get("fee_apr") or 0)
    reward = float(p.get("reward_apr") or 0)
    tvl = float(p.get("tvl_usd") or 0)
    vol = float(p.get("vol_24h_usd") or 0)
    vol_tvl = vol / tvl if tvl > 0 else 0.0
    daily = est_fee_usd_day(p)

    organic = min(34.0, math.log1p(max(0.0, daily)) * 4.4 + math.log1p(max(0.0, real)) * 2.4)
    organic += min(8.0, math.log1p(max(0.0, reward)) * 1.1)
    if 0.25 <= vol_tvl <= 4.0:
        organic += 12.0
    elif 0.08 <= vol_tvl <= 8.0:
        organic += 6.0
    elif vol_tvl > 12.0:
        organic -= 10.0
    organic = max(0.0, min(48.0, organic))

    if 250_000 <= tvl <= 12_000_000:
        capacity = 16.0
    elif 120_000 <= tvl <= 40_000_000:
        capacity = 10.0
    elif tvl < 80_000:
        capacity = 1.0
    else:
        capacity = 6.0

    t0, t1 = _sym(p, "token0_symbol") or _sym(p, "token0"), _sym(p, "token1_symbol") or _sym(p, "token1")
    safety = 8.0 if (t0 in _MAJOR or t1 in _MAJOR) else 2.0
    if p.get("token0_verified") and p.get("token1_verified"):
        safety += 5.0
    if not p.get("wash_trade_flag"):
        safety += 3.0
    if reward > 80 and real < 8:
        safety -= 8.0
    safety = max(0.0, min(18.0, safety))

    bonus = 0.0
    if hedge.get("hedgeable"):
        funding = float(hedge.get("funding_apr") or 0)
        bonus = min(9.9, 5.0 if funding >= -5 else 2.0)

    score = organic + capacity + safety + bonus
    if meta.get("trap_risk"):
        score *= 0.4
    if meta.get("unverified_token_risk"):
        score -= 6.0
    if p.get("unverified_gauge"):
        score = min(score, 42.0)
    if real <= 0 and reward <= 0:
        score = min(score, 35.0)
    return round(max(0.0, min(99.9, score)), 1)


def is_hidden_gem_pool(p: dict[str, Any], trap: bool) -> bool:
    """Pools that actually pay: fee dollars/day, or a verified fee/reward APR you can deploy into."""
    if trap or p.get("wash_trade_flag") or p.get("unverified_gauge"):
        return False
    tvl = float(p.get("tvl_usd") or 0)
    real = float(p.get("real_fee_apr") or 0)
    reward = float(p.get("reward_apr") or 0)
    total = float(p.get("total_real_apr") if p.get("total_real_apr") is not None else real + reward)
    vol = float(p.get("vol_24h_usd") or 0)
    vol_tvl = vol / tvl if tvl > 0 else 0.0
    daily = est_fee_usd_day(p)
    if tvl < 80_000 or tvl > 80_000_000:
        return False
    if vol_tvl > 12:
        return False
    if total > 400:
        return False
    pays_fees = daily >= 200 or (real >= 8 and vol >= 25_000 and tvl >= 100_000)
    pays_rewards = reward >= 15 and tvl >= 150_000 and real >= 0
    return pays_fees or pays_rewards