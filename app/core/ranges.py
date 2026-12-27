"""Volatility-based LP range suggestions and 30/90 day comparisons."""

from __future__ import annotations

import math
from typing import Any

from app.core.local_replay import realized_vol_pct, replay_daily_range
from app.core.replay import llama_daily_prices, run_replay

_MIN_WIDTH = 0.02
_MAX_WIDTH = 0.45


def _clamp_width(width: float) -> float:
    return max(_MIN_WIDTH, min(_MAX_WIDTH, width))


def suggest_ranges(
    *,
    p_now: float,
    daily_prices: list[float],
    quoted_lower: float | None = None,
    quoted_upper: float | None = None,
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
    if quoted_lower and quoted_upper and quoted_upper > quoted_lower > 0:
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
    return await llama_daily_prices(chain, token0, token1, days, end)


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
    history_30, err_30 = await load_price_history(chain, token0, token1, 30)
    history_90, err_90 = await load_price_history(chain, token0, token1, 90)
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
        )
        local["source"] = "daily_prices"
        local["range_lower"] = lower
        local["range_upper"] = upper
        return local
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
        return {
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
        }
    if history:
        local = replay_daily_range(
            history,
            p_lower=float(suggestion["p_lower"]),
            p_upper=float(suggestion["p_upper"]),
            capital_usd=capital_usd,
            fee_apr=fee_apr,
            reward_apr=reward_apr,
            apr_already_concentrated=apr_already_concentrated,
        )
        local["source"] = "daily_prices"
        local["vfat_reason"] = None if not vfat else (vfat.get("reason") or vfat.get("status"))
        return local
    return {
        "source": "none",
        "kind": "estimate",
        "status": "failed",
        "verified": False,
        "reason": (vfat or {}).get("reason") or hist_err or "No historical window available",
        "days": days,
    }
