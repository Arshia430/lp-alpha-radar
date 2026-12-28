"""Daily-price LP replay used when VFAT cannot finish a window.

Results from this module are estimates. They are never labeled as verified
historical VFAT swap replays.
"""

from __future__ import annotations

import math
from typing import Any

from app.core.calculator import scale_apr_for_range
from app.core.v3_math import amount0_at_price, amount1_at_price, liquidity_from_value


def _stdev(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    var = sum((x - mean) ** 2 for x in values) / (len(values) - 1)
    return math.sqrt(max(0.0, var))


def realized_vol_pct(prices: list[float]) -> float | None:
    rets: list[float] = []
    for a, b in zip(prices, prices[1:]):
        if a > 0 and b > 0:
            rets.append(math.log(b / a))
    if len(rets) < 3:
        return None
    return _stdev(rets) * math.sqrt(365.0) * 100.0


def _replay_v2(
    prices: list[tuple[str, float, float]],
    capital_usd: float,
    fee_apr: float,
    reward_apr: float,
) -> dict[str, Any]:
    """Full-range constant-product replay. LP value is not the same as holding."""
    _, px0_0, px1_0 = prices[0]
    x0 = (capital_usd * 0.5) / px0_0
    y0 = (capital_usd * 0.5) / px1_0
    invariant = x0 * y0
    last_lp = capital_usd
    last_hodl = capital_usd
    series = []
    for ts, px0, px1 in prices:
        if px0 <= 0 or px1 <= 0:
            return {"status": "failed", "verified": False, "kind": "estimate", "reason": "Non-positive daily mark"}
        last_lp = 2.0 * math.sqrt(invariant * px0 * px1)
        last_hodl = x0 * px0 + y0 * px1
        series.append({"t": ts, "price": px0 / px1, "lp_usd": last_lp, "hodl_usd": last_hodl, "in_range": True})
    days = max(1, len(prices) - 1)
    fee_usd = capital_usd * (fee_apr / 100.0) * days / 365.0
    reward_usd = capital_usd * (reward_apr / 100.0) * days / 365.0
    ending = last_lp + fee_usd + reward_usd
    return {
        "status": "unverified",
        "verified": False,
        "kind": "estimate",
        "reason": "V2 constant-product estimate; price range is not applied",
        "days": days,
        "deposit_usd": capital_usd,
        "ending_value_usd": round(ending, 2),
        "principal_end_usd": round(last_lp, 2),
        "hodl_end_usd": round(last_hodl, 2),
        "fees_usd": round(fee_usd, 2),
        "emissions_usd": round(reward_usd, 2),
        "pnl_usd": round(ending - capital_usd, 2),
        "pnl_vs_hodl_usd": round(ending - last_hodl, 2),
        "price_change_usd": round(last_lp - capital_usd, 2),
        "time_in_range_pct": None,
        "fee_apr_quoted": fee_apr,
        "fee_apr_used": round(fee_apr, 4),
        "reward_apr_used": round(reward_apr, 4),
        "apr_scale": 1.0,
        "apr_rescaled_for_range": False,
        "series": series,
        "start_price": px0_0 / px1_0,
        "end_price": prices[-1][1] / prices[-1][2],
    }


def replay_daily_range(
    prices: list[tuple[str, float, float]],
    *,
    p_lower: float,
    p_upper: float,
    capital_usd: float,
    fee_apr: float,
    reward_apr: float = 0.0,
    apr_already_concentrated: bool = False,
    quoted_lower: float | None = None,
    quoted_upper: float | None = None,
    concentrated_liquidity: bool = True,
    band_min_pct: float | None = None,
    band_max_pct: float | None = None,
    quote_ref_price: float | None = None,
    quote_token1_usd: float | None = None,
    liquidity_model: str = "concentrated",
) -> dict[str, Any]:
    """Walk daily USD marks and estimate LP fees, IL, and HODL."""
    if len(prices) < 3 or p_lower <= 0 or p_upper <= p_lower or capital_usd <= 0:
        return {
            "status": "failed",
            "verified": False,
            "kind": "estimate",
            "reason": "Need at least 3 daily prices and a valid range",
        }
    ts0, px0_0, px1_0 = prices[0]
    if px0_0 <= 0 or px1_0 <= 0:
        return {"status": "failed", "verified": False, "kind": "estimate", "reason": "Bad start prices"}
    p0 = px0_0 / px1_0
    if liquidity_model == "v2" or (not concentrated_liquidity and liquidity_model == "v2"):
        return _replay_v2(prices, capital_usd, fee_apr, reward_apr)
    if not concentrated_liquidity:
        return {
            "status": "failed",
            "verified": False,
            "kind": "estimate",
            "reason": "This product is not a concentrated or V2 pool, so a historical profit is not estimated",
        }
    liquidity = liquidity_from_value(capital_usd / px1_0, p0, p_lower, p_upper)
    if liquidity <= 0:
        return {"status": "failed", "verified": False, "kind": "estimate", "reason": "Could not size LP"}
    x0 = amount0_at_price(liquidity, p0, p_lower, p_upper)
    y0 = amount1_at_price(liquidity, p0, p_lower, p_upper)
    in_range_days = 0
    series: list[dict[str, Any]] = []
    last_lp = capital_usd
    last_hodl = capital_usd
    for ts, px0, px1 in prices:
        if px0 <= 0 or px1 <= 0:
            return {
                "status": "failed",
                "verified": False,
                "kind": "estimate",
                "reason": "Non-positive daily mark",
            }
        price = px0 / px1
        x = amount0_at_price(liquidity, price, p_lower, p_upper)
        y = amount1_at_price(liquidity, price, p_lower, p_upper)
        lp = x * px0 + y * px1
        hodl = x0 * px0 + y0 * px1
        in_range = p_lower <= price <= p_upper
        if in_range:
            in_range_days += 1
        last_lp = lp
        last_hodl = hodl
        series.append(
            {
                "t": ts,
                "price": price,
                "lp_usd": lp,
                "hodl_usd": hodl,
                "in_range": in_range,
            }
        )
    days = max(1, len(prices) - 1)
    time_in_range = in_range_days / len(prices) * 100.0
    last_pair = prices[-1][1] / prices[-1][2]
    if quote_ref_price and quote_ref_price > 0 and quote_token1_usd and quote_token1_usd > 0:
        p_ref = quote_ref_price
        px1_ref = quote_token1_usd
    else:
        p_ref = last_pair
        px1_ref = prices[-1][2]
    if band_min_pct is not None and band_max_pct is not None and p_ref > 0:
        quoted_lower = p_ref * (1.0 + float(band_min_pct) / 100.0)
        quoted_upper = p_ref * (1.0 + float(band_max_pct) / 100.0)
    fee_used, fee_scale, fee_rescaled = scale_apr_for_range(
        fee_apr,
        p0,
        p_lower,
        p_upper,
        apr_already_concentrated=apr_already_concentrated,
        quoted_lower=quoted_lower,
        quoted_upper=quoted_upper,
        concentrated_liquidity=concentrated_liquidity,
        deposit_price=p0,
        quote_ref_price=p_ref,
        deposit_token1_usd=px1_0,
        quote_token1_usd=px1_ref,
    )
    reward_used, reward_scale, reward_rescaled = scale_apr_for_range(
        reward_apr,
        p0,
        p_lower,
        p_upper,
        apr_already_concentrated=apr_already_concentrated and reward_apr > 0,
        quoted_lower=quoted_lower,
        quoted_upper=quoted_upper,
        concentrated_liquidity=concentrated_liquidity,
        deposit_price=p0,
        quote_ref_price=p_ref,
        deposit_token1_usd=px1_0,
        quote_token1_usd=px1_ref,
    )
    fee_usd = capital_usd * (fee_used / 100.0) * (time_in_range / 100.0) * days / 365.0
    reward_usd = capital_usd * (reward_used / 100.0) * (time_in_range / 100.0) * days / 365.0
    ending = last_lp + fee_usd + reward_usd
    hodl_end = last_hodl
    peak = capital_usd
    worst = 0.0
    for row in series:
        peak = max(peak, float(row["lp_usd"]))
        if peak > 0:
            worst = max(worst, (peak - float(row["lp_usd"])) / peak)
    return {
        "status": "unverified",
        "verified": False,
        "kind": "estimate",
        "reason": "Daily USD marks and quoted APR; not a VFAT swap-level replay",
        "days": days,
        "deposit_usd": capital_usd,
        "ending_value_usd": round(ending, 2),
        "principal_end_usd": round(last_lp, 2),
        "hodl_end_usd": round(hodl_end, 2),
        "fees_usd": round(fee_usd, 2),
        "emissions_usd": round(reward_usd, 2),
        "pnl_usd": round(ending - capital_usd, 2),
        "pnl_vs_hodl_usd": round(ending - hodl_end, 2),
        "price_change_usd": round(last_lp - capital_usd, 2),
        "time_in_range_pct": round(time_in_range, 2),
        "drawdown_pct": round(worst * 100.0, 2),
        "fee_method": "daily_apr_estimate",
        "fee_apr_quoted": fee_apr,
        "fee_apr_used": round(fee_used, 4),
        "reward_apr_used": round(reward_used, 4),
        "apr_scale": round(fee_scale if fee_apr > 0 else reward_scale, 4),
        "apr_rescaled_for_range": bool(fee_rescaled or reward_rescaled),
        "series": series,
        "start_price": p0,
        "end_price": prices[-1][1] / prices[-1][2],
    }
