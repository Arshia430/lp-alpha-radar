"""Lighter DEX + Hyperliquid funding and mark prices."""

from __future__ import annotations

import asyncio
from typing import Any

from app.clients.http_client import safe_get_json_detail, safe_post_json_detail
from app.config import perp_ticker

HL_INFO = "https://api.hyperliquid.xyz/info"
LIGHTER_FUNDING = "https://mainnet.zklighter.elliot.ai/api/v1/funding-rates"

_cache: dict[str, Any] = {"hl": None, "lighter": None, "ts": 0.0}
_CACHE_TTL = 45.0
_last_status: dict[str, dict[str, Any]] = {
    "lighter": {"count": 0, "error": None},
    "hyperliquid": {"count": 0, "error": None},
}


def perp_source_status() -> dict[str, dict[str, Any]]:
    return dict(_last_status)


async def _fetch_hyperliquid() -> dict[str, dict[str, float]]:
    raw, err = await safe_post_json_detail(HL_INFO, {"type": "metaAndAssetCtxs"})
    out: dict[str, dict[str, float]] = {}
    if err or not raw or not isinstance(raw, list) or len(raw) < 2:
        _last_status["hyperliquid"] = {"count": 0, "error": err or "invalid payload"}
        return out
    meta, ctxs = raw[0], raw[1]
    universe = meta.get("universe") or []
    for i, asset in enumerate(universe):
        if i >= len(ctxs):
            break
        name = (asset.get("name") or "").upper()
        ctx = ctxs[i] or {}
        mark = float(ctx.get("markPx") or 0)
        funding = float(ctx.get("funding") or 0)
        funding_apr = funding * 24 * 365 * 100
        out[name] = {"mark_px": mark, "funding_apr": funding_apr, "venue": "Hyperliquid"}
    _last_status["hyperliquid"] = {"count": len(out), "error": None}
    return out


async def _fetch_lighter() -> dict[str, dict[str, float]]:
    data, err = await safe_get_json_detail(LIGHTER_FUNDING)
    out: dict[str, dict[str, float]] = {}
    if err or not data:
        _last_status["lighter"] = {"count": 0, "error": err or "empty response"}
        return out
    items = data.get("funding_rates") or data.get("data") or data
    if isinstance(items, dict):
        items = items.get("items") or []
    if not isinstance(items, list):
        _last_status["lighter"] = {"count": 0, "error": "invalid list"}
        return out
    for row in items:
        sym = (
            row.get("symbol") or row.get("market") or row.get("ticker") or ""
        ).upper().replace("-PERP", "").replace("_PERP", "")
        rate = float(
            row.get("rate") or row.get("funding_rate") or row.get("fundingRate") or 0
        )
        mark = float(
            row.get("mark_price") or row.get("markPrice") or row.get("index_price") or 0
        )
        funding_apr = rate * 24 * 365 * 100 if abs(rate) < 0.01 else rate * 100
        out[sym] = {
            "mark_px": mark,
            "funding_apr": funding_apr,
            "venue": "Lighter (0% Fee)",
        }
    _last_status["lighter"] = {"count": len(out), "error": None}
    return out


async def refresh_perp_cache(force: bool = False) -> None:
    import time

    now = time.time()
    if not force and _cache["hl"] and now - _cache["ts"] < _CACHE_TTL:
        return
    hl_task = _fetch_hyperliquid()
    lt_task = _fetch_lighter()
    hl, lt = await asyncio.gather(hl_task, lt_task)
    _cache["hl"] = hl
    _cache["lighter"] = lt
    _cache["ts"] = now


def hedge_quote_for_token(symbol: str) -> dict[str, Any]:
    ticker = perp_ticker(symbol)
    if not ticker:
        return {
            "hedgeable": False,
            "ticker": None,
            "mark_px": 0.0,
            "funding_apr": 0.0,
            "venue": None,
        }
    lt = _cache.get("lighter") or {}
    hl = _cache.get("hl") or {}
    if ticker in lt and lt[ticker].get("mark_px", 0) > 0:
        row = lt[ticker]
        return {
            "hedgeable": True,
            "ticker": ticker,
            "mark_px": row["mark_px"],
            "funding_apr": row["funding_apr"],
            "venue": row["venue"],
        }
    if ticker in hl:
        row = hl[ticker]
        return {
            "hedgeable": True,
            "ticker": ticker,
            "mark_px": row["mark_px"],
            "funding_apr": row["funding_apr"],
            "venue": row["venue"],
        }
    return {
        "hedgeable": False,
        "ticker": ticker,
        "mark_px": 0.0,
        "funding_apr": 0.0,
        "venue": None,
    }


async def get_mark_funding(ticker: str) -> dict[str, Any]:
    await refresh_perp_cache()
    return hedge_quote_for_token(ticker)