"""Exact Uniswap V3 CLMM liquidity, hedge sizing, liq price, rebalance ladder."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from app.config import ISOLATED_LEVERAGE, LIQ_PRICE_BUFFER

Mode = Literal["volatile_stable", "volatile_volatile"]
Exempt = Literal["none", "token0", "token1"]


@dataclass
class V3PositionInputs:
    lp_value_usd: float
    p_now: float
    p_a: float
    p_b: float
    volatile_is_token0: bool = True
    mode: Mode = "volatile_stable"
    exempt_token: Exempt = "none"
    volatile_usd: float = 0.0
    capital_usd: float = 0.0
    token0_usd: float = 0.0
    token1_usd: float = 0.0


def _sqrt(x: float) -> float:
    if x <= 0:
        return 0.0
    return math.sqrt(x)


def liquidity_from_value(V: float, P: float, P_a: float, P_b: float) -> float:
    """Liquidity for value V in token1 units.

    In range, V = L * (2*sqrt(P) - P/sqrt(P_b) - sqrt(P_a)).
    Below the range the deposit is all token0: V = L * (1/sqrt(P_a) - 1/sqrt(P_b)) * P.
    Above the range the deposit is all token1: V = L * (sqrt(P_b) - sqrt(P_a)).
    """
    if V <= 0 or P <= 0 or P_a <= 0 or P_b <= P_a:
        return 0.0
    sa, sb, sp = _sqrt(P_a), _sqrt(P_b), _sqrt(P)
    if P <= P_a:
        denom = P * (1.0 / sa - 1.0 / sb)
    elif P >= P_b:
        denom = sb - sa
    else:
        denom = 2.0 * sp - P / sb - sa
    if denom <= 1e-12:
        return 0.0
    return V / denom


def amount0_at_price(L: float, P: float, P_a: float, P_b: float) -> float:
    """Token0 amount x(P') with clamping at range bounds."""
    sa, sb, sp = _sqrt(P_a), _sqrt(P_b), _sqrt(P)
    if P <= P_a:
        return L * (1.0 / sa - 1.0 / sb)
    if P >= P_b:
        return 0.0
    return L * (1.0 / sp - 1.0 / sb)


def amount1_at_price(L: float, P: float, P_a: float, P_b: float) -> float:
    sa, sb, sp = _sqrt(P_a), _sqrt(P_b), _sqrt(P)
    if P <= P_a:
        return 0.0
    if P >= P_b:
        return L * (sb - sa)
    return L * (sp - sa)


def volatile_units_at_price(
    L: float,
    P: float,
    P_a: float,
    P_b: float,
    volatile_is_token0: bool,
) -> float:
    if volatile_is_token0:
        return amount0_at_price(L, P, P_a, P_b)
    # P is token1 per token0, so token1 inventory is already the volatile amount.
    return amount1_at_price(L, P, P_a, P_b)


def hedge_units(
    volatile_units: float,
    mode: Mode,
    exempt_token: Exempt,
    volatile_is_token0: bool,
) -> float:
    if mode == "volatile_stable":
        return volatile_units
    if exempt_token == "none":
        return volatile_units
    if exempt_token == "token0" and volatile_is_token0:
        return 0.0
    if exempt_token == "token1" and not volatile_is_token0:
        return 0.0
    return volatile_units


def short_liquidation_price(entry_price: float, leverage: float = ISOLATED_LEVERAGE) -> float:
    """Short liq: P * (1 + 1/leverage - buffer)."""
    if entry_price <= 0 or leverage <= 0:
        return 0.0
    return entry_price * (1.0 + 1.0 / leverage - LIQ_PRICE_BUFFER)


def delta_drift_pct(
    lp_value_usd: float,
    p_now: float,
    target_short_units: float,
    current_short_units: float,
) -> float:
    if lp_value_usd <= 0:
        return 0.0
    drift_usd = abs((target_short_units - current_short_units) * p_now)
    return (drift_usd / lp_value_usd) * 100.0


def range_status(p_now: float, p_a: float, p_b: float) -> str:
    if p_now < p_a or p_now > p_b:
        return "OUT OF RANGE"
    to_a = abs(p_now - p_a) / p_now * 100 if p_now else 0
    to_b = abs(p_b - p_now) / p_now * 100 if p_now else 0
    nearest = min(to_a, to_b)
    if nearest < 1.5:
        return "NEAR BOUND < 1.5%"
    return "IN RANGE"


@dataclass
class RebalanceStep:
    step: int
    price: float
    target_short_units: float
    delta_units: float
    action: str
    highlight: bool = False
    target_short_usd: float = 0.0


def build_rebalance_ladder(
    inputs: V3PositionInputs,
    leverage: float = ISOLATED_LEVERAGE,
    steps: int = 9,
) -> list[RebalanceStep]:
    L = liquidity_from_value(inputs.lp_value_usd, inputs.p_now, inputs.p_a, inputs.p_b)
    ladder: list[RebalanceStep] = []
    prev_short = 0.0
    for i in range(steps):
        if steps == 1:
            frac = 0.0
        else:
            frac = i / (steps - 1)
        price = inputs.p_a + frac * (inputs.p_b - inputs.p_a)
        v_units = volatile_units_at_price(
            L, price, inputs.p_a, inputs.p_b, inputs.volatile_is_token0
        )
        target = hedge_units(
            v_units, inputs.mode, inputs.exempt_token, inputs.volatile_is_token0
        )
        delta = target - prev_short
        if abs(delta) < 1e-12:
            action = "Hold"
        elif delta > 0:
            action = "Increase Short"
        else:
            action = "Partial Reduce-Only Close"
        if inputs.volatile_is_token0:
            step_usd = (inputs.token1_usd * price) if inputs.token1_usd > 0 else price
        else:
            step_usd = (inputs.token0_usd / price) if inputs.token0_usd > 0 and price > 0 else inputs.volatile_usd
        ladder.append(
            RebalanceStep(
                step=i + 1,
                price=price,
                target_short_units=target,
                delta_units=delta,
                action=action,
                target_short_usd=target * step_usd,
            )
        )
        prev_short = target

    # Emergency close at P_b
    v_pb = volatile_units_at_price(
        L, inputs.p_b, inputs.p_a, inputs.p_b, inputs.volatile_is_token0
    )
    target_pb = hedge_units(
        v_pb, inputs.mode, inputs.exempt_token, inputs.volatile_is_token0
    )
    emergency_delta = 0.0 - prev_short if prev_short > 0 else 0.0
    ladder.append(
        RebalanceStep(
            step=steps + 1,
            price=inputs.p_b,
            target_short_units=0.0,
            delta_units=emergency_delta,
            action="EMERGENCY 100% REDUCE-ONLY CLOSE ON MARK PRICE",
            highlight=True,
        )
    )
    return ladder


@dataclass
class HedgeSnapshot:
    liquidity: float
    volatile_units: float
    short_units: float
    short_usd: float
    isolated_margin_usd: float
    liquidation_price: float
    delta_drift_pct: float


def compute_hedge_snapshot(
    inputs: V3PositionInputs,
    current_short_units: float,
    leverage: float = ISOLATED_LEVERAGE,
) -> HedgeSnapshot:
    L = liquidity_from_value(inputs.lp_value_usd, inputs.p_now, inputs.p_a, inputs.p_b)
    v_units = volatile_units_at_price(
        L, inputs.p_now, inputs.p_a, inputs.p_b, inputs.volatile_is_token0
    )
    short_u = hedge_units(
        v_units, inputs.mode, inputs.exempt_token, inputs.volatile_is_token0
    )
    volatile_px = inputs.volatile_usd if inputs.volatile_usd > 0 else inputs.p_now
    short_usd = short_u * volatile_px
    margin = short_usd / leverage if leverage > 0 else 0.0
    liq = short_liquidation_price(volatile_px, leverage)
    capital = inputs.capital_usd if inputs.capital_usd > 0 else inputs.lp_value_usd
    drift = delta_drift_pct(capital, volatile_px, short_u, current_short_units)
    return HedgeSnapshot(
        liquidity=L,
        volatile_units=v_units,
        short_units=short_u,
        short_usd=short_usd,
        isolated_margin_usd=margin,
        liquidation_price=liq,
        delta_drift_pct=drift,
    )