"""Build the default 30-day historical plan result and separate shock scenarios."""

from __future__ import annotations

from typing import Any

from app.core.calculator import concentrated_il_pct, simulate_range
from app.core.profit import estimate_plan_profit, profit_breakdown
from app.core.quote import quoted_price_band, route_aprs
from app.core.ranges import _one_window
from app.core.rebalance import estimate_move_cost


def _num(value: Any) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def historical_profit_card(
    window: dict[str, Any] | None,
    *,
    capital_usd: float,
    days: int = 30,
) -> dict[str, Any]:
    """Turn a 30-day window into the main profit card.

    LP and holding are compared on the same window. Fees and rewards are
    shown as parts of the LP result and are not added a second time.
    """
    period = f"Last {days} days"
    if not window or window.get("status") == "failed" or _num(window.get("pnl_usd")) is None:
        return {
            "available": False,
            "period_label": period,
            "kind": "unavailable",
            "kind_label": "Historical result unavailable",
            "verified": False,
            "headline": None,
            "reason": (window or {}).get("reason") or "No 30-day history for this range.",
            "notes": ["No historical profit is shown because the 30-day window is missing."],
        }
    capital = float(capital_usd)
    fees = _num(window.get("fees_usd"))
    rewards = _num(window.get("rewards_usd") if window.get("rewards_usd") is not None else window.get("emissions_usd"))
    lp_pnl = _num(window.get("pnl_usd"))
    ending = _num(window.get("ending_value_usd"))
    hodl_end = _num(window.get("hodl_end_usd"))
    price_change = _num(window.get("price_change_usd"))
    if price_change is None and ending is not None and fees is not None:
        price_change = ending - capital - fees - (rewards or 0.0)
    gas = _num(window.get("gas_usd"))
    swap = _num(window.get("swap_usd"))
    hodl_profit = None if hodl_end is None else hodl_end - capital
    vs_hodl = None
    if lp_pnl is not None and hodl_profit is not None:
        vs_hodl = lp_pnl - hodl_profit
    verified = bool(window.get("verified")) and window.get("kind") == "historical" and window.get("source") == "vfat"
    kind = "historical" if window.get("source") == "vfat" else "estimate"
    if verified:
        kind_label = "Historical result"
        headline_note = "Verified historical LP result"
    elif kind == "historical":
        kind_label = "Unverified historical result"
        headline_note = "Unverified — not actual profit"
    else:
        kind_label = "Estimate"
        headline_note = "Estimate from daily prices — not actual profit"
    card = profit_breakdown(
        capital_usd=capital,
        fees_usd=fees,
        rewards_usd=0.0 if rewards is None else rewards,
        price_change_usd=price_change,
        gas_usd=gas,
        swap_usd=swap,
        hodl_usd=hodl_profit,
        kind="historical" if kind == "historical" else "estimate",
        verified=verified,
        missing=[name for name, value in (("gas_usd", gas), ("swap_usd", swap)) if value is None],
        notes=[
            "LP and holding use the same 30-day window and starting amount.",
            "Fees and rewards are scaled to this range and are not added again.",
            "Gas and swap costs are entry and exit estimates, deducted once.",
            (window.get("reason") or "").rstrip(".") + "." if window.get("reason") else "",
            window.get("cost_note") or "",
        ],
    )
    # pnl_usd already deducts entry and exit costs once.
    if lp_pnl is not None:
        card["net_profit_usd"] = round(lp_pnl, 2)
        card["net_profit_pct"] = round(lp_pnl / capital * 100.0, 2) if capital else None
    card["available"] = True
    card["period_label"] = period
    card["period_days"] = days
    card["headline_note"] = headline_note
    card["hodl_profit_usd"] = None if hodl_profit is None else round(hodl_profit, 2)
    card["vs_hodl_usd"] = None if vs_hodl is None else round(vs_hodl, 2)
    card["lp_end_usd"] = None if ending is None else round(ending, 2)
    card["hodl_end_usd"] = None if hodl_end is None else round(hodl_end, 2)
    card["source"] = window.get("source")
    card["status"] = window.get("status")
    card["verified"] = verified
    card["kind"] = kind
    card["kind_label"] = kind_label
    card["time_in_range_pct"] = window.get("time_in_range_pct")
    return card


def shock_scenarios(
    *,
    capital_usd: float,
    fee_apr: float,
    p_now: float,
    p_lower: float,
    p_upper: float,
    chain: str,
    fee_tier: float | None,
    apr_already_concentrated: bool,
    quoted_lower: float | None,
    quoted_upper: float | None,
    volatile_is_token0: bool = True,
    quote_label: str = "pair price",
) -> dict[str, Any]:
    sim = simulate_range(
        capital_usd,
        fee_apr,
        p_now,
        p_lower,
        p_upper,
        apr_already_concentrated=apr_already_concentrated,
        quoted_lower=quoted_lower,
        quoted_upper=quoted_upper,
    )
    costs = estimate_move_cost(chain, capital_usd, fee_tier)
    rows = []
    for key, ratio, label in (
        ("m10", 0.90, f"{quote_label} −10%"),
        ("m20", 0.80, f"{quote_label} −20%"),
        ("p20", 1.20, f"{quote_label} +20%"),
        ("p50", 1.50, f"{quote_label} +50%"),
    ):
        il = capital_usd * concentrated_il_pct(p_now, p_now * ratio, p_lower, p_upper)
        # Pair price is token1 per token0. A pair-price drop raises the token1 USD price.
        if volatile_is_token0:
            hodl = capital_usd * (0.5 * ratio + 0.5) - capital_usd
        else:
            hodl = capital_usd * (0.5 + 0.5 / ratio) - capital_usd
        est = estimate_plan_profit(
            capital_usd=capital_usd,
            daily_yield_usd=float(sim["daily_yield_usd"]),
            days=30,
            il_usd=il,
            hodl_profit_usd=hodl,
        )
        _ = costs
        rows.append(
            {
                "id": key,
                "label": label,
                "lp_profit_usd": est["net_profit_usd"],
                "hodl_profit_usd": round(hodl, 2),
                "vs_hodl_usd": est["vs_hodl_usd"],
                "price_change_usd": round(il, 2),
                "fees_usd": est["fees_usd"],
            }
        )
    return {
        "label": "Price-shock scenarios",
        "note": f"These shocks move the quoted price, {quote_label}. They are not the last 30 days and not actual profit.",
        "rows": rows,
        "simulation": sim,
    }


async def run_plan_history(
    *,
    pool: dict[str, Any],
    capital_usd: float,
    p_now: float,
    suggestion: dict[str, Any],
    history: list[tuple[str, float, float]] | None,
    hist_err: str | None,
) -> dict[str, Any]:
    fee_apr, reward_apr, route = route_aprs(pool)
    window = await _one_window(
        chain=str(pool.get("chain") or ""),
        pool_address=str(pool.get("pool_address") or ""),
        days=30,
        suggestion=suggestion,
        p_now=p_now,
        capital_usd=capital_usd,
        fee_apr=fee_apr,
        reward_apr=reward_apr,
        history=history,
        hist_err=hist_err,
        pool_meta=pool,
        apr_already_concentrated=bool(pool.get("apr_already_concentrated")),
        quoted_lower=quoted_price_band(pool, p_now)[0],
        quoted_upper=quoted_price_band(pool, p_now)[1],
    )
    window["yield_route"] = route
    window["fee_apr_quoted"] = fee_apr
    window["reward_apr_quoted"] = reward_apr
    return window
