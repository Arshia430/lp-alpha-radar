"""Live enrichment for saved LP positions."""

from __future__ import annotations

from typing import Any

from app.clients import perps
from app.config import DELTA_DRIFT_ALERT, FUNDING_WARN_APR
from app.core.pool_intel import live_ratio_price
from app.core import v3_math
from app.core.v3_math import V3PositionInputs


async def enrich_position(row: dict[str, Any]) -> dict[str, Any]:
    base_ticker = row.get("base_ticker") or row.get("hedge_ticker") or "ETH"
    quote_ticker = row.get("quote_ticker") or "USD"
    mode = row.get("mode", "volatile_stable")
    hedge = await perps.get_mark_funding(str(base_ticker))
    base_mark = float(hedge.get("mark_px") or row.get("entry_price") or 0)
    quote_mark = 1.0
    quote: dict = {}
    if mode == "volatile_volatile" and quote_ticker != "USD" and "/" not in quote_ticker:
        q = await perps.get_mark_funding(str(quote_ticker))
        quote_mark = float(q.get("mark_px") or 0)
        p_now = live_ratio_price(base_mark, quote_mark, float(row.get("entry_price") or 0))
        pricing_mode = "ratio"
    else:
        p_now = base_mark
        pricing_mode = "usd"
    quote_ticker = str(row.get("quote_ticker") or "")
    if "/" in quote_ticker and row.get("pool_address"):
        from app.cache import get_cached_pools
        from app.core.quote import pair_quote

        pool = next(
            (
                p
                for p in get_cached_pools()
                if str(p.get("pool_address") or "").lower() == str(row.get("pool_address") or "").lower()
            ),
            None,
        )
        quote = pair_quote(pool or {})
        if (not quote.get("available")) and pool and pool.get("token0_address") and pool.get("token1_address"):
            from app.core.ranges import load_price_history

            history, _ = await load_price_history(
                str(pool.get("chain") or row.get("chain") or ""),
                str(pool.get("token0_address")),
                str(pool.get("token1_address")),
                7,
            )
            quote = pair_quote(pool, history)
        if quote.get("available") and quote.get("price"):
            p_now = float(quote["price"])
            pricing_mode = "pair"
    token0_usd = float((quote or {}).get("token0_usd") or 0) if isinstance(quote, dict) else 0.0
    token1_usd = float((quote or {}).get("token1_usd") or 0) if isinstance(quote, dict) else 0.0
    capital = float(row["lp_capital_usd"])
    volatile_is_token0 = bool(row.get("volatile_is_token0", True))
    volatile_usd = token0_usd if volatile_is_token0 else token1_usd
    if volatile_usd <= 0:
        # quote_mark defaults to 1.0 and is not a USD price for a missing pair quote.
        volatile_usd = base_mark if base_mark > 0 else 0.0
    inputs = V3PositionInputs(
        lp_value_usd=(capital / token1_usd) if token1_usd > 0 else capital,
        p_now=p_now,
        p_a=float(row["p_lower"]),
        p_b=float(row["p_upper"]),
        volatile_is_token0=volatile_is_token0,
        mode=mode,  # type: ignore[arg-type]
        exempt_token=row.get("exempt_token", "none"),  # type: ignore[arg-type]
        volatile_usd=volatile_usd,
        capital_usd=capital,
        token0_usd=token0_usd,
        token1_usd=token1_usd,
    )
    snap = v3_math.compute_hedge_snapshot(
        inputs, float(row.get("current_short_units") or 0), float(row.get("leverage") or 10)
    )
    liquidation_price = snap.liquidation_price
    target = float(snap.short_units)
    current = float(row.get("current_short_units") or 0)
    delta = target - current
    ticker = str(base_ticker)
    tol = max(0.01, abs(target) * 0.02)
    if abs(delta) <= tol:
        hedge_action = "DELTA BALANCED ✓"
    elif delta > 0:
        hedge_action = f"ADD SHORT +{delta:.2f} [{ticker}]"
    else:
        hedge_action = f"REDUCE SHORT -{abs(delta):.2f} [{ticker}]"
    status = v3_math.range_status(p_now, inputs.p_a, inputs.p_b)
    funding = float(hedge.get("funding_apr") or 0)
    alerts: list[str] = []
    nearest = min(
        abs(p_now - inputs.p_a) / p_now * 100 if p_now else 0,
        abs(inputs.p_b - p_now) / p_now * 100 if p_now else 0,
    )
    if status == "OUT OF RANGE":
        alerts.append("OUT OF RANGE — rebalance LP or hedge")
    elif status.startswith("NEAR") or nearest <= 1.5:
        alerts.append(f"NEAR RANGE BOUND — {nearest:.2f}% from the closest edge")
    if snap.delta_drift_pct > DELTA_DRIFT_ALERT:
        alerts.append(f"Delta drift {snap.delta_drift_pct:.1f}% > {DELTA_DRIFT_ALERT}%")
    if funding < FUNDING_WARN_APR:
        alerts.append(f"Funding {funding:.1f}% APR — short pays heavily")
    ladder = v3_math.build_rebalance_ladder(inputs, float(row.get("leverage") or 10))
    next_step = ladder[-2] if len(ladder) >= 2 else None
    inst = next_step.action if next_step else "Monitor"
    span = inputs.p_b - inputs.p_a
    bar_pct = ((p_now - inputs.p_a) / span * 100) if span > 0 else 50.0
    return {
        **row,
        "mark_px": p_now,
        "liquidation_price": liquidation_price,
        "base_mark": base_mark,
        "quote_mark": quote_mark,
        "pricing_mode": pricing_mode,
        "funding_apr": funding,
        "range_status": status,
        "delta_drift_pct": snap.delta_drift_pct,
        "target_short_units": snap.short_units,
        "rebalance_hint": inst,
        "hedge_action": hedge_action,
        "alerts": alerts,
        "range_bar_pct": max(0.0, min(100.0, bar_pct)),
        "dist_to_lower_pct": abs(p_now - inputs.p_a) / p_now * 100 if p_now else 0,
        "dist_to_upper_pct": abs(inputs.p_b - p_now) / p_now * 100 if p_now else 0,
    }