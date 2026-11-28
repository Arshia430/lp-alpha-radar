"""CLMM range concentration, IL, and break-even helpers."""

from __future__ import annotations

import math


def concentration_multiplier(p_lower: float, p_upper: float, cap: float = 12.0) -> float:
    if p_lower <= 0 or p_upper <= p_lower:
        return 1.0
    ratio = math.sqrt(p_lower / p_upper)
    denom = 1.0 - ratio
    if denom <= 1e-9:
        return 1.0
    return max(1.0, min(cap, 1.0 / denom / 4.0))


def il_pct(price_ratio: float) -> float:
    """Classic 50/50 IL as a fraction (negative). price_ratio = P_new / P_now."""
    r = price_ratio
    if r <= 0:
        return -1.0
    return 2.0 * math.sqrt(r) / (1.0 + r) - 1.0


def simulate_range(
    capital_usd: float,
    total_real_apr: float,
    p_now: float,
    p_lower: float,
    p_upper: float,
) -> dict[str, float]:
    mult = concentration_multiplier(p_lower, p_upper)
    conc_apr = total_real_apr * mult
    daily = capital_usd * (conc_apr / 100.0) / 365.0
    weekly = daily * 7.0
    shocks = {
        "m10": 0.90,
        "m20": 0.80,
        "p20": 1.20,
        "p50": 1.50,
    }
    out: dict[str, float] = {
        "concentration_multiplier": round(mult, 3),
        "concentrated_apr": round(conc_apr, 2),
        "daily_yield_usd": round(daily, 2),
        "weekly_yield_usd": round(weekly, 2),
    }
    for key, ratio in shocks.items():
        frac = il_pct(ratio)
        out[f"il_{key}_pct"] = round(frac * 100.0, 2)
        out[f"il_{key}_usd"] = round(capital_usd * frac, 2)
    il10 = abs(out["il_m10_usd"])
    out["break_even_days"] = round(il10 / daily, 1) if daily > 1e-9 else 0.0
    _ = p_now
    return out
