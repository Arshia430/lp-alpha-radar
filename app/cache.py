"""In-memory scan cache and background refresh orchestration."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from app import scanner

logger = logging.getLogger("lp_alpha.cache")

REFRESH_INTERVAL_SEC = 180

SCAN_CACHE: dict[str, Any] = {
    "pools": [],
    "scan_id": 0,
    "source_status": {
        "geckoterminal": {"count": 0, "error": None},
        "defillama": {"count": 0, "error": None},
        "vfat": {"count": 0, "error": None},
        "lighter": {"count": 0, "error": None},
        "hyperliquid": {"count": 0, "error": None},
    },
    "last_updated_utc": None,
    "is_refreshing": False,
}

_refresh_lock = asyncio.Lock()


def cache_meta() -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    last = SCAN_CACHE.get("last_updated_utc")
    age = None
    next_in = REFRESH_INTERVAL_SEC
    if last:
        try:
            dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
            age = (now - dt).total_seconds()
            next_in = max(0.0, REFRESH_INTERVAL_SEC - age)
        except ValueError:
            age = None
    return {
        "last_updated_utc": last,
        "cache_age_seconds": age,
        "next_refresh_in_seconds": next_in,
        "is_refreshing": SCAN_CACHE.get("is_refreshing", False),
        "scan_id": SCAN_CACHE.get("scan_id", 0),
        "source_status": SCAN_CACHE.get("source_status", {}),
    }


async def _execute_scan() -> None:
    try:
        pools, status = await scanner.scan_all_with_status()
        SCAN_CACHE["pools"] = pools
        SCAN_CACHE["source_status"] = status
        SCAN_CACHE["last_updated_utc"] = datetime.now(timezone.utc).isoformat()
        logger.info("Scan cache updated: %s pools", len(pools))
    except Exception as exc:
        logger.exception("Scan refresh failed: %s", exc)
    finally:
        SCAN_CACHE["is_refreshing"] = False


async def run_full_scan() -> None:
    async with _refresh_lock:
        if SCAN_CACHE["is_refreshing"]:
            return
        SCAN_CACHE["is_refreshing"] = True
    await _execute_scan()


async def trigger_refresh() -> dict[str, Any]:
    async with _refresh_lock:
        if SCAN_CACHE["is_refreshing"]:
            return {
                "status": "already_running",
                "scan_id": int(SCAN_CACHE.get("scan_id") or 0),
                "is_refreshing": True,
            }
        SCAN_CACHE["scan_id"] = int(SCAN_CACHE.get("scan_id") or 0) + 1
        scan_id = SCAN_CACHE["scan_id"]
        SCAN_CACHE["is_refreshing"] = True
    asyncio.create_task(_execute_scan())
    return {"status": "started", "scan_id": scan_id, "is_refreshing": True}


async def background_refresh_loop() -> None:
    await run_full_scan()
    while True:
        await asyncio.sleep(REFRESH_INTERVAL_SEC)
        await run_full_scan()


def get_cached_pools(chain: str | None = None) -> list[dict[str, Any]]:
    pools = SCAN_CACHE.get("pools") or []
    if not chain or chain == "all":
        return list(pools)
    return [p for p in pools if p.get("chain") == chain]