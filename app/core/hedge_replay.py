"""Historical LP + short-hedge replay using public Hyperliquid and Lighter data."""

from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

from app.clients.http_client import safe_get_json_detail, safe_post_json_detail
from app.clients.perps import HL_INFO
from app.config import perp_ticker
from app.core.local_replay import replay_daily_range
from app.core.quote import is_concentrated_liquidity, liquidity_model
from app.core.ranges import load_price_history
from app.core.v3_math import short_liquidation_price, volatile_units_at_price, liquidity_from_value

LIGHTER_BASE = "https://mainnet.zklighter.elliot.ai/api/v1"
HL_TAKER_FEE = 0.00045  # published Hyperliquid taker fee; labeled estimate when fills are unknown
LIGHTER_TAKER_FEE = 0.0

_MARKET_CACHE: dict[str, tuple[float, dict[str, int]]] = {}


def _now_ms() -> int:
    return int(time.time() * 1000)


async def lighter_market_ids() -> dict[str, int]:
    cached = _MARKET_CACHE.get("lighter")
    if cached and cached[0] > time.time():
        return cached[1]
    data, err = await safe_get_json_detail(f"{LIGHTER_BASE}/orderBooks", retries=2, timeout_s=20.0)
    out: dict[str, int] = {}
    books = []
    if isinstance(data, dict):
        books = data.get("order_books") or []
    for row in books:
        if not isinstance(row, dict):
            continue
        if str(row.get("market_type") or "") != "perp":
            continue
        sym = str(row.get("symbol") or "").upper().replace("-PERP", "")
        try:
            out[sym] = int(row.get("market_id"))
        except (TypeError, ValueError):
            continue
    if out:
        _MARKET_CACHE["lighter"] = (time.time() + 3600, out)
    _ = err
    return out


async def fetch_hl_funding(coin: str, start_ms: int, end_ms: int) -> tuple[list[dict[str, Any]], str | None]:
    rows: list[dict[str, Any]] = []
    cursor = start_ms
    for _ in range(8):
        payload = {"type": "fundingHistory", "coin": coin, "startTime": cursor, "endTime": end_ms}
        data, err = await safe_post_json_detail(HL_INFO, payload)
        if err or not isinstance(data, list):
            return rows, err or "Hyperliquid funding history unavailable"
        if not data:
            break
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                rows.append(
                    {
                        "time": int(item["time"]),
                        "rate": float(item["fundingRate"]),
                    }
                )
            except (KeyError, TypeError, ValueError):
                continue
        last = int(data[-1].get("time") or cursor)
        if last <= cursor or len(data) < 500:
            break
        cursor = last + 1
    if not rows:
        return [], "Hyperliquid funding history empty"
    return rows, None


async def fetch_hl_candles(coin: str, start_ms: int, end_ms: int) -> tuple[list[dict[str, Any]], str | None]:
    payload = {
        "type": "candleSnapshot",
        "req": {"coin": coin, "interval": "1d", "startTime": start_ms, "endTime": end_ms},
    }
    data, err = await safe_post_json_detail(HL_INFO, payload)
    if err or not isinstance(data, list):
        return [], err or "Hyperliquid candles unavailable"
    out: list[dict[str, Any]] = []
    for item in data:
        try:
            out.append(
                {
                    "t": int(item["t"]),
                    "o": float(item["o"]),
                    "h": float(item["h"]),
                    "l": float(item["l"]),
                    "c": float(item["c"]),
                }
            )
        except (KeyError, TypeError, ValueError):
            continue
    if len(out) < 3:
        return [], "Hyperliquid candles incomplete"
    return out, None


async def fetch_lighter_funding(symbol: str, start_s: int, end_s: int) -> tuple[list[dict[str, Any]], str | None]:
    markets = await lighter_market_ids()
    market_id = markets.get(symbol.upper())
    if market_id is None:
        return [], f"Lighter market id missing for {symbol}"
    query = urlencode(
        {
            "market_id": market_id,
            "resolution": "1h",
            "start_timestamp": start_s,
            "end_timestamp": end_s,
            "count_back": 0,
        }
    )
    data, err = await safe_get_json_detail(f"{LIGHTER_BASE}/fundings?{query}", retries=2, timeout_s=20.0)
    if err or not isinstance(data, dict):
        return [], err or "Lighter funding history unavailable"
    rows: list[dict[str, Any]] = []
    for item in data.get("fundings") or []:
        try:
            ts = int(item.get("timestamp") or 0)
            if ts > 10_000_000_000:
                ts = ts // 1000
            # /fundings rate is in percentage points. 0.0012 means 0.000012.
            rate = float(item.get("rate") or 0) / 100.0
            direction = str(item.get("direction") or "").lower()
            # Positive rate with direction long means longs pay shorts.
            signed = rate if direction != "short" else -rate
            rows.append({"time": ts * 1000, "rate": signed})
        except (TypeError, ValueError):
            continue
    if not rows:
        return [], "Lighter funding history empty"
    return rows, None


async def fetch_lighter_candles(symbol: str, start_s: int, end_s: int) -> tuple[list[dict[str, Any]], str | None]:
    markets = await lighter_market_ids()
    market_id = markets.get(symbol.upper())
    if market_id is None:
        return [], f"Lighter market id missing for {symbol}"
    query = urlencode(
        {
            "market_id": market_id,
            "resolution": "1d",
            "start_timestamp": start_s,
            "end_timestamp": end_s,
            "count_back": 0,
        }
    )
    data, err = await safe_get_json_detail(f"{LIGHTER_BASE}/candles?{query}", retries=2, timeout_s=20.0)
    if err or not isinstance(data, dict):
        return [], err or "Lighter candles unavailable"
    out: list[dict[str, Any]] = []
    for item in data.get("c") or []:
        try:
            out.append(
                {
                    "t": int(item["t"]),
                    "o": float(item["o"]),
                    "h": float(item["h"]),
                    "l": float(item["l"]),
                    "c": float(item["c"]),
                }
            )
        except (KeyError, TypeError, ValueError):
            continue
    if len(out) < 3:
        return [], "Lighter candles incomplete"
    return out, None


def apply_short_hedge(
    *,
    prices: list[tuple[str, float, float]],
    candles: list[dict[str, Any]],
    funding: list[dict[str, Any]],
    p_lower: float,
    p_upper: float,
    capital_usd: float,
    leverage: float,
    fee_rate: float,
    volatile_is_token0: bool = True,
    liquidity_model: str = "concentrated",
) -> dict[str, Any]:
    if len(prices) < 3:
        return {"status": "failed", "verified": False, "reason": "Need daily LP prices"}
    if liquidity_model not in {"concentrated", "v2"}:
        return {
            "status": "failed",
            "verified": False,
            "reason": "Hedge replay is only estimated for concentrated or V2 pools",
        }
    _, px0, px1 = prices[0]
    # Pool price stays token1 per token0. Bounds use that same quote.
    p0 = px0 / px1
    if liquidity_model == "v2":
        x0 = (capital_usd * 0.5) / px0
        y0 = (capital_usd * 0.5) / px1
        invariant = x0 * y0
        liquidity = 0.0
        short_units = x0 if volatile_is_token0 else y0
    else:
        invariant = 0.0
        liquidity = liquidity_from_value(capital_usd / px1, p0, p_lower, p_upper)
        short_units = volatile_units_at_price(liquidity, p0, p_lower, p_upper, volatile_is_token0)
    entry_units = short_units
    entry_usd = px0 if volatile_is_token0 else px1
    liq = short_liquidation_price(entry_usd, leverage)
    hedge_pnl = 0.0
    funding_pnl = 0.0
    liquidated = False
    max_high = entry_usd
    prev_usd = entry_usd
    candle_by_day = {}
    for c in candles:
        day = datetime.fromtimestamp(c["t"] / 1000, tz=timezone.utc).date().isoformat()
        candle_by_day[day] = c
    fund_by_day: dict[str, float] = {}
    for row in funding:
        day = datetime.fromtimestamp(row["time"] / 1000, tz=timezone.utc).date().isoformat()
        fund_by_day[day] = fund_by_day.get(day, 0.0) + float(row["rate"])
    path: list[dict[str, Any]] = []
    for ts, a, b in prices:
        price = a / b
        vol_usd = a if volatile_is_token0 else b
        day = ts[:10]
        candle = candle_by_day.get(day)
        high = float(candle["h"]) if candle else vol_usd
        max_high = max(max_high, high)
        if not liquidated and high >= liq > 0:
            liquidated = True
            hedge_pnl += -short_units * (liq - prev_usd)
            short_units = 0.0
        elif not liquidated:
            hedge_pnl += -short_units * (vol_usd - prev_usd)
            rate = fund_by_day.get(day)
            if rate is not None:
                funding_pnl += short_units * vol_usd * rate
            if liquidity_model == "v2":
                x = math.sqrt(invariant * b / a) if a > 0 else 0.0
                y = math.sqrt(invariant * a / b) if b > 0 else 0.0
                short_units = x if volatile_is_token0 else y
            else:
                short_units = volatile_units_at_price(liquidity, price, p_lower, p_upper, volatile_is_token0)
        path.append({"t": ts, "price": price, "short_units": short_units, "hedge_pnl": hedge_pnl})
        prev_usd = liq if liquidated else vol_usd
    exit_usd = prev_usd
    open_close_fees = (abs(entry_units) * entry_usd + abs(short_units) * exit_usd) * fee_rate
    missing: list[str] = []
    if not funding:
        missing.append("funding_history")
    if not candles:
        missing.append("candles")
    return {
        "status": "unverified" if missing else "historical",
        "verified": not missing and not liquidated,
        "kind": "historical" if funding and candles else "estimate",
        "short_units_end": short_units,
        "entry_price": entry_usd,
        "liquidation_price": liq,
        "max_high": max_high,
        "liquidated": liquidated,
        "hedge_trading_usd": round(hedge_pnl - open_close_fees, 2),
        "hedge_funding_usd": None if not funding else round(funding_pnl, 2),
        "trading_fees_usd": round(open_close_fees, 2),
        "fee_rate": fee_rate,
        "fee_note": "Open and close fees use the venue taker rate; intra-range hedge resizes are marked but not charged extra fills.",
        "missing": missing,
        "path": path[-8:],
    }


async def replay_lp_with_hedge(
    *,
    chain: str,
    token0: str,
    token1: str,
    p_lower: float,
    p_upper: float,
    capital_usd: float,
    fee_apr: float,
    reward_apr: float,
    days: int,
    venue: str,
    ticker: str,
    leverage: float = 10.0,
    volatile_is_token0: bool = True,
    apr_already_concentrated: bool = False,
    quoted_lower: float | None = None,
    quoted_upper: float | None = None,
    pool_meta: dict | None = None,
) -> dict[str, Any]:
    if days not in (7, 30, 90):
        return {"status": "failed", "verified": False, "reason": "days must be 7, 30, or 90"}
    mapped = perp_ticker(ticker) or ticker.upper()
    history, hist_err = await load_price_history(chain, token0, token1, days)
    if not history:
        return {
            "status": "failed",
            "verified": False,
            "kind": "estimate",
            "reason": hist_err or "Daily token prices unavailable",
        }
    lp = replay_daily_range(
        history,
        p_lower=p_lower,
        p_upper=p_upper,
        capital_usd=capital_usd,
        fee_apr=fee_apr,
        reward_apr=reward_apr,
        apr_already_concentrated=apr_already_concentrated,
        quoted_lower=quoted_lower,
        quoted_upper=quoted_upper,
        concentrated_liquidity=is_concentrated_liquidity(pool_meta or {"category": "CLMM / DEX"}),
        liquidity_model=liquidity_model(pool_meta or {"category": "CLMM / DEX"}),
        band_min_pct=(pool_meta or {}).get("apr_band_min_pct"),
        band_max_pct=(pool_meta or {}).get("apr_band_max_pct"),
        quote_ref_price=history[-1][1] / history[-1][2],
        quote_token1_usd=history[-1][2],
    )
    from app.core.rebalance import estimate_round_trip_cost

    costs = estimate_round_trip_cost(chain, capital_usd, None)
    if lp.get("pnl_usd") is not None:
        lp["gross_pnl_usd"] = lp["pnl_usd"]
        lp["gas_usd"] = costs["gas_usd"]
        lp["swap_usd"] = costs["swap_usd"]
        lp["pnl_usd"] = round(float(lp["pnl_usd"]) - float(costs["total_usd"]), 2)
    end_ms = _now_ms()
    start_ms = end_ms - days * 86400 * 1000
    venue_l = (venue or "hyperliquid").lower()
    if "lighter" in venue_l:
        funding, fund_err = await fetch_lighter_funding(mapped, start_ms // 1000, end_ms // 1000)
        candles, candle_err = await fetch_lighter_candles(mapped, start_ms // 1000, end_ms // 1000)
        fee_rate = LIGHTER_TAKER_FEE
        venue_name = "Lighter"
    else:
        funding, fund_err = await fetch_hl_funding(mapped, start_ms, end_ms)
        candles, candle_err = await fetch_hl_candles(mapped, start_ms, end_ms)
        fee_rate = HL_TAKER_FEE
        venue_name = "Hyperliquid"
    hedge = apply_short_hedge(
        prices=history,
        candles=candles,
        funding=funding,
        p_lower=p_lower,
        p_upper=p_upper,
        capital_usd=capital_usd,
        leverage=leverage,
        fee_rate=fee_rate,
        volatile_is_token0=volatile_is_token0,
        liquidity_model=liquidity_model(pool_meta or {"category": "CLMM / DEX"}),
    )
    notes = [
        "LP path uses daily USD marks and quoted APR, so the combined result stays unverified.",
        "Funding and candles come from the selected venue when the public history is available.",
    ]
    if fund_err:
        notes.append(fund_err)
    if candle_err:
        notes.append(candle_err)
    lp_pnl = lp.get("pnl_usd")
    hedge_trade = hedge.get("hedge_trading_usd")
    hedge_fund = hedge.get("hedge_funding_usd")
    combined = None
    if lp_pnl is not None and hedge_trade is not None:
        combined = float(lp_pnl) + float(hedge_trade) + (0.0 if hedge_fund is None else float(hedge_fund))
    return {
        "status": "unverified",
        "verified": False,
        "kind": "historical" if funding and candles else "estimate",
        "venue": venue_name,
        "ticker": mapped,
        "days": days,
        "lp": lp,
        "hedge": hedge,
        "combined_pnl_usd": None if combined is None else round(combined, 2),
        "funding_error": fund_err,
        "candle_error": candle_err,
        "notes": notes,
        "reason": "Combined LP + hedge replay uses historical venue data where present and daily LP estimates otherwise",
    }
