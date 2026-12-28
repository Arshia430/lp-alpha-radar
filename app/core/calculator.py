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
    deposit_price: float | None = None,
    quote_ref_price: float | None = None,
    deposit_token1_usd: float | None = None,
    quote_token1_usd: float | None = None,
) -> tuple[float, float, bool]:
    """Return (apr_for_chosen_range, displayed_multiplier, rescaled).

    VFAT average APR is already quoted for a concentrated band. The chosen
    range is scaled by actual deposited liquidity versus the quoted band's
    liquidity at the quoted band's own reference price. A missing comparison
    never falls back to the unscaled quoted APR. Vaults are not scaled.
    """
    if not concentrated_liquidity:
        return quoted_apr, 1.0, False
    p_dep = deposit_price if deposit_price and deposit_price > 0 else p_now
    p_ref = quote_ref_price if quote_ref_price and quote_ref_price > 0 else p_now
    v_dep = 1.0 / deposit_token1_usd if deposit_token1_usd and deposit_token1_usd > 0 else 1.0
    v_ref = 1.0 / quote_token1_usd if quote_token1_usd and quote_token1_usd > 0 else 1.0
    chosen_l = liquidity_from_value(v_dep, p_dep, chosen_lower, chosen_upper)
    if apr_already_concentrated and quoted_lower and quoted_upper and quoted_upper > quoted_lower:
        quoted_l = liquidity_from_value(v_ref, p_ref, quoted_lower, quoted_upper)
        if chosen_l <= 0 or quoted_l <= 0:
            return 0.0, 0.0, True
        scale = chosen_l / quoted_l
        return quoted_apr * scale, scale, abs(scale - 1.0) > 0.02
    if apr_already_concentrated:
        # The quote is already concentrated, but its reference band is missing.
        return quoted_apr, 1.0, False
    if chosen_l <= 0 or p_ref <= 0:
        return 0.0, 0.0, True
    full_l = v_ref / (2.0 * math.sqrt(p_ref))
    if full_l <= 0:
        return 0.0, 0.0, True
    scale = chosen_l / full_l
    return quoted_apr * scale, scale, True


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
    earning_apr = apr_used
    if concentrated_liquidity and (p_now <= p_lower or p_now >= p_upper):
        earning_apr = 0.0
    daily = capital_usd * (earning_apr / 100.0) / 365.0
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
