"""In-memory scan cache and background refresh orchestration."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from app import scanner
from app.core import wide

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


def _publish_partial(pools: list[dict[str, Any]]) -> None:
    """Show VFAT pools during the first scan. Later scans keep the full list until they finish."""
    if not SCAN_CACHE["pools"]:
        SCAN_CACHE["pools"] = pools
        SCAN_CACHE["last_updated_utc"] = datetime.now(timezone.utc).isoformat()


async def _execute_scan() -> None:
    try:
        pools, status = await scanner.scan_all_with_status(on_partial=_publish_partial)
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

_SLIM_FIELDS = (
    "name",
    "chain",
    "dex",
    "category",
    "tvl_usd",
    "vol_24h_usd",
    "net_apr",
    "prior_week_apr",
    "yield_route",
    "apr_band_min_pct",
    "apr_band_max_pct",
    "trap_risk",
    "quality_ok",
    "quality_flags",
    "vfat_supported",
    "pair_type",
)


def pool_uid(pool: dict[str, Any]) -> str:
    return str(pool.get("uid") or f"{pool.get('chain')}:{pool.get('pool_address') or pool.get('pool_id') or pool.get('name')}")


def find_pool(uid: str = "", address: str = "") -> dict[str, Any] | None:
    """Return the full record of one pool from either ranking."""
    if uid.startswith("wide:"):
        pool = wide.plan_pool(uid)
        return scanner.prepare_plan_pool(pool) if pool else None
    wanted = address.lower()
    for pool in SCAN_CACHE.get("pools") or []:
        if (uid and pool_uid(pool) == uid) or (wanted and str(pool.get("pool_address") or "").lower() == wanted):
            return pool
    pool = wide.plan_pool(address=wanted) if wanted else None
    return scanner.prepare_plan_pool(pool) if pool else None


def _slim_pools() -> dict[str, Any]:
    rows = []
    for pool in SCAN_CACHE.get("pools") or []:
        row = {k: pool[k] for k in _SLIM_FIELDS if pool.get(k) is not None}
        row["uid"] = pool_uid(pool)
        row["hedgeable"] = bool((pool.get("hedge") or {}).get("hedgeable"))
        rows.append(row)
    status = SCAN_CACHE.get("source_status") or {}
    return {
        "updated_at": SCAN_CACHE.get("last_updated_utc"),
        "degraded": sorted(name for name, row in status.items() if (row or {}).get("error")),
        "rows": rows,
    }


class Snapshot:
    """A JSON body serialized and compressed once per data version, not once per request."""

    def __init__(self, build: Callable[[], dict[str, Any]], version: Callable[[], Any]) -> None:
        self._build = build
        self._version = version
        self._key: Any = None
        self._lock = asyncio.Lock()
        self.plain = b""
        self.gzipped = b""
        self.etag = ""

    def _render(self) -> None:
        self.plain = json.dumps(self._build(), ensure_ascii=False, separators=(",", ":"), default=str).encode()
        self.gzipped = gzip.compress(self.plain, 6, mtime=0)
        # Weak, because the gzip and plain bodies share it.
        self.etag = f'W/"{hashlib.sha256(self.plain).hexdigest()[:20]}"'

    async def ready(self) -> Snapshot:
        async with self._lock:
            key = self._version()
            if not self.etag or key != self._key:
                await asyncio.to_thread(self._render)
                self._key = key
        return self


wide_snapshot = Snapshot(wide.payload, wide.payload_version)
pools_snapshot = Snapshot(
    _slim_pools, lambda: (SCAN_CACHE.get("last_updated_utc"), id(SCAN_CACHE.get("pools")))
)
