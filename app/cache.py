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
    "source_status": {
        "geckoterminal": {"count": 0, "error": None},
        "defillama": {"count": 0, "error": None},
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
        "source_status": SCAN_CACHE.get("source_status", {}),
    }


async def run_full_scan() -> None:
    async with _refresh_lock:
        if SCAN_CACHE["is_refreshing"]:
            return
        SCAN_CACHE["is_refreshing"] = True
    try:
        pools, status = await scanner.scan_all_with_status()
        SCAN_CACHE["pools"] = pools
        SCAN_CACHE["source_status"] = status
        SCAN_CACHE["last_updated_utc"] = datetime.now(timezone.utc).isoformat()
        logger.info(
            "Scan cache updated: %s pools | GT=%s LL=%s",
            len(pools),
            status.get("geckoterminal", {}).get("count"),
            status.get("defillama", {}).get("count"),
        )
    except Exception as exc:
        logger.exception("Scan refresh failed: %s", exc)
    finally:
        SCAN_CACHE["is_refreshing"] = False


async def trigger_refresh() -> bool:
    if SCAN_CACHE["is_refreshing"]:
        return False
    asyncio.create_task(run_full_scan())
    return True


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