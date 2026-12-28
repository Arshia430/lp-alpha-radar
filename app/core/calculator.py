"""CLMM range concentration, IL, and break-even helpers."""

from __future__ import annotations

import math

from app.core.v3_math import amount0_at_price, amount1_at_price, liquidity_from_value


def _sqrt(x: float) -> float:
    return math.sqrt(x) if x > 0 else 0.0


def liquidity_ratio(
    p_lower: float,
    p_upper: float,
    p_now: float | None = None,
) -> float:
    """Uncapped in-range liquidity versus a full-range position at the same price."""
    if p_lower <= 0 or p_upper <= p_lower:
        return 1.0
    if p_now is None or p_now <= 0:
        p_now = math.sqrt(p_lower * p_upper)
    if p_now <= p_lower or p_now >= p_upper:
        return 0.0
    sa, sb, sp = _sqrt(p_lower), _sqrt(p_upper), _sqrt(p_now)
    denom = 2.0 * sp - p_now / sb - sa
    if denom <= 1e-12:
        return 1.0
    return (2.0 * sp) / denom


def concentration_multiplier(
    p_lower: float,
    p_upper: float,
    p_now: float | None = None,
    cap: float | None = None,
) -> float:
    """Capital efficiency of [p_lower, p_upper] versus a full-range position.

    Scaling uses the uncapped ratio. ``cap`` is optional and only applied when
    a caller asks for a bounded display multiplier.
    """
    raw = liquidity_ratio(p_lower, p_upper, p_now)
    if raw <= 0:
        return 0.0
    if cap is None:
        return raw
    return min(cap, raw)


def scale_apr_for_range(
    quoted_apr: float,
    p_now: float,
    chosen_lower: float,
    chosen_upper: float,
    *,
    apr_already_concentrated: bool,
    quoted_lower: float | None = None,
    quoted_upper: float | None = None,
    concentrated_liquidity: bool = True,
) -> tuple[float, float, bool]:
    """Return (apr_for_chosen_range, displayed_multiplier, rescaled).

    VFAT average APR is already quoted for a concentrated band. Multiplying it
    by another concentration factor would double-count. Pool-wide fee APR from
    a concentrated-liquidity pool is scaled by the uncapped liquidity ratio.
    Vaults and other non-CLMM yields are not scaled.
    """
    if not concentrated_liquidity:
        return quoted_apr, 1.0, False
    chosen_mult = liquidity_ratio(chosen_lower, chosen_upper, p_now)
    if apr_already_concentrated and quoted_lower and quoted_upper and quoted_upper > quoted_lower:
        quoted_mult = liquidity_ratio(quoted_lower, quoted_upper, p_now)
        if quoted_mult > 1e-9 and chosen_mult > 0:
            scale = chosen_mult / quoted_mult
            return quoted_apr * scale, scale, abs(scale - 1.0) > 0.02
        return quoted_apr, 1.0, False
    if apr_already_concentrated:
        return quoted_apr, 1.0, False
    if chosen_mult <= 0:
        return 0.0, 0.0, True
    return quoted_apr * chosen_mult, chosen_mult, True


def il_pct(price_ratio: float) -> float:
    """Classic 50/50 full-range IL as a fraction (negative). price_ratio = P_new / P_now."""
    r = price_ratio
    if r <= 0:
        return -1.0
    return 2.0 * math.sqrt(r) / (1.0 + r) - 1.0


def concentrated_il_pct(p_now: float, p_new: float, p_lower: float, p_upper: float) -> float:
    """Impermanent loss versus holding the initial tokens, for a CLMM range."""
    if min(p_now, p_new, p_lower, p_upper) <= 0 or p_upper <= p_lower:
        return il_pct(p_new / p_now if p_now else 0.0)
    liquidity = liquidity_from_value(1.0, p_now, p_lower, p_upper)
    if liquidity <= 0:
        return il_pct(p_new / p_now)
    x0 = amount0_at_price(liquidity, p_now, p_lower, p_upper)
    y0 = amount1_at_price(liquidity, p_now, p_lower, p_upper)
    x1 = amount0_at_price(liquidity, p_new, p_lower, p_upper)
    y1 = amount1_at_price(liquidity, p_new, p_lower, p_upper)
    hodl = x0 * p_new + y0
    lp = x1 * p_new + y1
    if hodl <= 1e-18:
        return -1.0
    return lp / hodl - 1.0


def simulate_range(
    capital_usd: float,
    total_real_apr: float,
    p_now: float,
    p_lower: float,
    p_upper: float,
    *,
    apr_already_concentrated: bool = False,
    quoted_lower: float | None = None,
    quoted_upper: float | None = None,
    concentrated_liquidity: bool = True,
) -> dict[str, float | str | bool]:
    apr_used, mult, rescaled = scale_apr_for_range(
        total_real_apr,
        p_now,
        p_lower,
        p_upper,
        apr_already_concentrated=apr_already_concentrated,
        quoted_lower=quoted_lower,
        quoted_upper=quoted_upper,
        concentrated_liquidity=concentrated_liquidity,
    )
    daily = capital_usd * (apr_used / 100.0) / 365.0
    weekly = daily * 7.0
    shocks = {
        "m10": 0.90,
        "m20": 0.80,
        "p20": 1.20,
        "p50": 1.50,
    }
    out: dict[str, float | str | bool] = {
        "concentration_multiplier": round(mult, 3),
        "concentrated_apr": round(apr_used, 2),
        "apr_already_concentrated": bool(apr_already_concentrated),
        "apr_rescaled_for_range": bool(rescaled),
        "daily_yield_usd": round(daily, 2),
        "weekly_yield_usd": round(weekly, 2),
        "il_model": "concentrated",
    }
    for key, ratio in shocks.items():
        frac = concentrated_il_pct(p_now, p_now * ratio, p_lower, p_upper)
        out[f"il_{key}_pct"] = round(frac * 100.0, 2)
        out[f"il_{key}_usd"] = round(capital_usd * frac, 2)
        full = il_pct(ratio)
        out[f"il_{key}_full_range_pct"] = round(full * 100.0, 2)
    il10 = abs(float(out["il_m10_usd"]))
    out["break_even_days"] = round(il10 / daily, 1) if daily > 1e-9 else 0.0
    return out
