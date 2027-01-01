"""Volatility-based LP range suggestions and 30/90 day comparisons."""

from __future__ import annotations

import asyncio
import math
import time
from typing import Any

from app.core.local_replay import realized_vol_pct, replay_daily_range
from app.core.quote import is_concentrated_liquidity, liquidity_model, pair_quote


def _quote_token1_usd(
    pool_meta: dict[str, Any] | None,
    history: list[tuple[str, float, float]] | None,
    p_now: float,
) -> float | None:
    quote = pair_quote(pool_meta or {}, history)
    token1 = quote.get("token1_usd")
    price = quote.get("price")
    if token1 and price and p_now > 0 and abs(float(price) - p_now) / p_now < 0.02:
        return float(token1)
    return None
from app.core.replay import llama_daily_prices, run_replay

_MIN_WIDTH = 0.02
_MAX_WIDTH = 0.45
OPEN_WIDTH_PCT = 50.0
# Wide enough that liquidity is within 1% of a true full-range position.
_FULL_RANGE_SPAN = 10_000.0
_HISTORY_TTL_S = 600.0
_HISTORY_MAX = 200
_HISTORY: dict[tuple[str, str, str, int], tuple[float, list[tuple[str, float, float]]]] = {}


def _clamp_width(width: float) -> float:
    return max(_MIN_WIDTH, min(_MAX_WIDTH, width))


def custom_range(p_now: float, width_pct: float, *, key: str = "custom", label: str = "Custom range") -> dict[str, Any]:
    """A symmetric range of ``width_pct`` percent on each side of the current price."""
    width = max(0.5, min(95.0, width_pct))
    return {
        "id": key,
        "label": label,
        "width_pct": round(width, 2),
        "p_lower": p_now * (1.0 - width / 100.0),
        "p_upper": p_now * (1.0 + width / 100.0),
        "lower_pct": round(-width, 2),
        "upper_pct": round(width, 2),
        "recommended": False,
    }


def suggest_ranges(
    *,
    p_now: float,
    daily_prices: list[float],
    quoted_lower: float | None = None,
    quoted_upper: float | None = None,
    liquidity_model: str = "concentrated",
) -> dict[str, Any]:
    vol = realized_vol_pct(daily_prices)
    # Convert annualized vol into a 30-day one-sigma move, then build bands.
    sigma_30 = ((vol or 40.0) / 100.0) * math.sqrt(30.0 / 365.0)
    bands = [
        ("narrow", "Narrow", _clamp_width(0.75 * sigma_30)),
        ("standard", "Recommended", _clamp_width(1.20 * sigma_30)),
        ("wide", "Wide", _clamp_width(2.00 * sigma_30)),
    ]
    suggestions: list[dict[str, Any]] = []
    for key, label, width in bands:
        lower = p_now * (1.0 - width)
        upper = p_now * (1.0 + width)
        suggestions.append(
            {
                "id": key,
                "label": label,
                "width_pct": round(width * 100.0, 2),
                "p_lower": lower,
                "p_upper": upper,
                "lower_pct": round(-width * 100.0, 2),
                "upper_pct": round(width * 100.0, 2),
                "recommended": key == "standard",
            }
        )
    suggestions.append(custom_range(p_now, OPEN_WIDTH_PCT, key="open", label="Open"))
    full = {
        "id": "full",
        "label": "Full range",
        "width_pct": None,
        "p_lower": p_now / _FULL_RANGE_SPAN,
        "p_upper": p_now * _FULL_RANGE_SPAN,
        "lower_pct": None,
        "upper_pct": None,
        "full_range": True,
        "recommended": False,
    }
    suggestions.append(full)
    if liquidity_model in {"v2", "stable"}:
        # These pools have no range to choose. Every deposit covers all prices.
        suggestions = [{**full, "recommended": True}]
    elif quoted_lower and quoted_upper and quoted_upper > quoted_lower > 0:
        suggestions.append(
            {
                "id": "quoted",
                "label": "Pool quoted band",
                "width_pct": round((quoted_upper - quoted_lower) / p_now * 100.0, 2) if p_now else None,
                "p_lower": quoted_lower,
                "p_upper": quoted_upper,
                "lower_pct": round((quoted_lower / p_now - 1.0) * 100.0, 2) if p_now else None,
                "upper_pct": round((quoted_upper / p_now - 1.0) * 100.0, 2) if p_now else None,
                "recommended": False,
            }
        )
    recommended = next(s for s in suggestions if s["recommended"])
    return {
        "p_now": p_now,
        "realized_vol_pct": None if vol is None else round(vol, 2),
        "vol_source": "daily USD ratio" if vol is not None else "fallback 40% because history was thin",
        "recommended": recommended,
        "suggestions": suggestions,
    }


def _ratio_series(prices: list[tuple[str, float, float]]) -> list[float]:
    out: list[float] = []
    for _, px0, px1 in prices:
        if px0 > 0 and px1 > 0:
            out.append(px0 / px1)
    return out


async def load_price_history(
    chain: str,
    token0: str,
    token1: str,
    days: int,
) -> tuple[list[tuple[str, float, float]] | None, str | None]:
    from datetime import datetime, timezone

    end = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    key = (chain.lower(), token0.lower(), token1.lower(), days)
    cached = _HISTORY.get(key)
    if cached and time.monotonic() - cached[0] < _HISTORY_TTL_S:
        return cached[1], None
    prices, err = await llama_daily_prices(chain, token0, token1, days, end)
    if prices:
        while len(_HISTORY) >= _HISTORY_MAX:
            _HISTORY.pop(next(iter(_HISTORY)))
        _HISTORY[key] = (time.monotonic(), prices)
    return prices, err


def clear_price_history() -> None:
    _HISTORY.clear()


def _quoted(pool_meta: dict[str, Any] | None, p_now: float) -> tuple[float | None, float | None]:
    from app.core.quote import quoted_price_band

    return quoted_price_band(pool_meta or {}, p_now)


def _apply_round_trip(
    window: dict[str, Any],
    capital_usd: float,
    pool_meta: dict[str, Any] | None,
) -> dict[str, Any]:
    from app.core.rebalance import estimate_round_trip_cost

    if window.get("status") == "failed" or window.get("pnl_usd") is None:
        return window
    meta = pool_meta or {}
    costs = estimate_round_trip_cost(str(meta.get("chain") or ""), capital_usd, meta.get("fee_tier"))
    gross = float(window["pnl_usd"])
    window["gross_pnl_usd"] = round(gross, 2)
    window["gas_usd"] = costs["gas_usd"]
    window["swap_usd"] = costs["swap_usd"]
    window["cost_note"] = costs["note"]
    window["pnl_usd"] = round(gross - float(costs["total_usd"]), 2)
    if window.get("ending_value_usd") is not None:
        window["ending_value_usd"] = round(float(window["ending_value_usd"]) - float(costs["total_usd"]), 2)
    hodl_end = window.get("hodl_end_usd")
    if hodl_end is not None:
        window["pnl_vs_hodl_usd"] = round(float(window["pnl_usd"]) - (float(hodl_end) - capital_usd), 2)
    return window


def width_pct_for_replay(p_now: float, p_lower: float, p_upper: float) -> float:
    if p_now <= 0:
        return 20.0
    side = max(abs(p_now - p_lower), abs(p_upper - p_now)) / p_now * 100.0
    return max(2.0, min(50.0, side))


async def compare_range_history(
    *,
    chain: str,
    pool_address: str,
    p_now: float,
    capital_usd: float,
    fee_apr: float,
    reward_apr: float,
    token0: str,
    token1: str,
    suggestions: list[dict[str, Any]],
    pool_meta: dict[str, Any] | None = None,
    apr_already_concentrated: bool = False,
) -> dict[str, Any]:
    (history_30, err_30), (history_90, err_90) = await asyncio.gather(
        load_price_history(chain, token0, token1, 30),
        load_price_history(chain, token0, token1, 90),
    )
    comparisons: list[dict[str, Any]] = []
    for suggestion in suggestions:
        row: dict[str, Any] = {
            "id": suggestion["id"],
            "label": suggestion["label"],
            "p_lower": suggestion["p_lower"],
            "p_upper": suggestion["p_upper"],
            "windows": {},
        }
        for days, history, hist_err in ((30, history_30, err_30), (90, history_90, err_90)):
            window = await _one_window(
                chain=chain,
                pool_address=pool_address,
                days=days,
                suggestion=suggestion,
                p_now=p_now,
                capital_usd=capital_usd,
                fee_apr=fee_apr,
                reward_apr=reward_apr,
                history=history,
                hist_err=hist_err,
                pool_meta=pool_meta,
                apr_already_concentrated=apr_already_concentrated,
                quoted_lower=_quoted(pool_meta, p_now)[0],
                quoted_upper=_quoted(pool_meta, p_now)[1],
            )
            row["windows"][str(days)] = window
        comparisons.append(row)
    return {
        "history_30_ok": history_30 is not None,
        "history_90_ok": history_90 is not None,
        "history_30_error": err_30,
        "history_90_error": err_90,
        "comparisons": comparisons,
    }


async def _one_window(
    *,
    chain: str,
    pool_address: str,
    days: int,
    suggestion: dict[str, Any],
    p_now: float,
    capital_usd: float,
    fee_apr: float,
    reward_apr: float,
    history: list[tuple[str, float, float]] | None,
    hist_err: str | None,
    pool_meta: dict[str, Any] | None,
    apr_already_concentrated: bool,
    quoted_lower: float | None = None,
    quoted_upper: float | None = None,
) -> dict[str, Any]:
    lower = float(suggestion["p_lower"])
    upper = float(suggestion["p_upper"])
    # VFAT backtests a centered tick width, not these absolute bounds.
    # Use the displayed lower and upper prices whenever daily history exists.
    if history:
        local = replay_daily_range(
            history,
            p_lower=lower,
            p_upper=upper,
            capital_usd=capital_usd,
            fee_apr=fee_apr,
            reward_apr=reward_apr,
            apr_already_concentrated=apr_already_concentrated,
            quoted_lower=quoted_lower,
            quoted_upper=quoted_upper,
            concentrated_liquidity=is_concentrated_liquidity(pool_meta or {}),
            liquidity_model=liquidity_model(pool_meta or {}),
            band_min_pct=(pool_meta or {}).get("apr_band_min_pct"),
            band_max_pct=(pool_meta or {}).get("apr_band_max_pct"),
            quote_ref_price=p_now,
            quote_token1_usd=_quote_token1_usd(pool_meta, history, p_now),
        )
        local["source"] = "daily_prices"
        local["range_lower"] = lower
        local["range_upper"] = upper
        return _apply_round_trip(local, capital_usd, pool_meta)
    width = width_pct_for_replay(p_now, lower, upper)
    vfat = None
    if pool_address:
        vfat = await run_replay(
            chain=chain,
            pool_address=pool_address,
            days=days,
            tick_spacing=(pool_meta or {}).get("tick_spacing"),
            width_pct=width,
            pool_meta=pool_meta,
        )
    if vfat and vfat.get("status") in ("verified", "unverified") and vfat.get("pnl_usd") is not None:
        vfat = {**vfat, "verified": False, "status": "unverified"}
        scale = capital_usd / 1000.0
        fees = None if vfat.get("fees_usd") is None else float(vfat["fees_usd"]) * scale
        rewards = None if vfat.get("emissions_usd") is None else float(vfat["emissions_usd"]) * scale
        ending = None if vfat.get("ending_value_usd") is None else float(vfat["ending_value_usd"]) * scale
        hodl = None if vfat.get("hodl_end_usd") is None else float(vfat["hodl_end_usd"]) * scale
        pnl = None if vfat.get("pnl_usd") is None else float(vfat["pnl_usd"]) * scale
        price_change = None
        if ending is not None and fees is not None:
            price_change = ending - capital_usd - fees - (rewards or 0.0)
        return _apply_round_trip(
            {
                "source": "vfat",
                "kind": "historical",
                "status": vfat.get("status"),
                "verified": bool(vfat.get("verified")),
                "reason": (vfat.get("reason") or "") + "; VFAT width is centered and is not the displayed absolute range",
                "days": days,
                "fees_usd": None if fees is None else round(fees, 2),
                "rewards_usd": None if rewards is None else round(rewards, 2),
                "price_change_usd": None if price_change is None else round(price_change, 2),
                "pnl_usd": None if pnl is None else round(pnl, 2),
                "hodl_end_usd": None if hodl is None else round(hodl, 2),
                "ending_value_usd": None if ending is None else round(ending, 2),
                "time_in_range_pct": vfat.get("time_in_range_pct"),
                "drawdown_pct": vfat.get("drawdown_pct"),
                "cached": vfat.get("cached"),
            },
            capital_usd,
            pool_meta,
        )
    return {
        "source": "none",
        "kind": "estimate",
        "status": "failed",
        "verified": False,
        "reason": (vfat or {}).get("reason") or hist_err or "No historical window available",
        "days": days,
    }
