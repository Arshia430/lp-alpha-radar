"""Optional live TVL. Failures return empty and never raise to the DeFi app."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from app.airdrop.config import DEFILLAMA_PROTOCOLS_URL, FETCH_TIMEOUT_SEC

logger = logging.getLogger("lp_alpha.airdrop")

_cache: dict[str, Any] = {"at": 0.0, "rows": []}
_CACHE_SEC = 600


async def fetch_protocol_index() -> list[dict[str, Any]]:
    """DefiLlama protocol list. Timeout + cache. Empty list on any error."""
    now = time.time()
    if _cache["rows"] and now - float(_cache["at"]) < _CACHE_SEC:
        return list(_cache["rows"])
    try:
        async with httpx.AsyncClient(timeout=FETCH_TIMEOUT_SEC, follow_redirects=True) as client:
            response = await client.get(DEFILLAMA_PROTOCOLS_URL)
            response.raise_for_status()
            data = response.json()
        if not isinstance(data, list):
            return list(_cache["rows"])
        _cache["at"] = now
        _cache["rows"] = data
        return data
    except Exception as exc:
        logger.warning("airdrop llama fetch failed: %s", exc)
        return list(_cache["rows"])
