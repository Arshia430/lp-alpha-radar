"""Shared httpx client with optional PROXY_URL."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx

logger = logging.getLogger("lp_alpha.http")

_client: httpx.AsyncClient | None = None
_lock = asyncio.Lock()


def proxy_url() -> str | None:
    url = os.getenv("PROXY_URL", "").strip()
    return url or None


async def get_client() -> httpx.AsyncClient:
    global _client
    async with _lock:
        if _client is None or _client.is_closed:
            proxy = proxy_url()
            _client = httpx.AsyncClient(
                timeout=httpx.Timeout(25.0, connect=10.0),
                proxy=proxy,
                headers={"User-Agent": "lp-alpha-radar/1.1"},
                follow_redirects=True,
            )
    return _client


async def close_client() -> None:
    global _client
    async with _lock:
        if _client is not None:
            await _client.aclose()
            _client = None


async def safe_get_json(url: str) -> dict[str, Any] | list[Any] | None:
    data, _ = await safe_get_json_detail(url)
    return data


async def safe_get_json_detail(url: str) -> tuple[Any | None, str | None]:
    try:
        client = await get_client()
        r = await client.get(url)
        r.raise_for_status()
        return r.json(), None
    except httpx.HTTPStatusError as exc:
        msg = f"HTTP {exc.response.status_code} for {url}"
        logger.warning(msg)
        return None, msg
    except Exception as exc:
        msg = f"{type(exc).__name__}: {exc} ({url})"
        logger.warning(msg)
        return None, msg


async def safe_post_json(url: str, body: dict[str, Any]) -> Any:
    data, _ = await safe_post_json_detail(url, body)
    return data


async def safe_post_json_detail(url: str, body: dict[str, Any]) -> tuple[Any | None, str | None]:
    try:
        client = await get_client()
        r = await client.post(url, json=body)
        r.raise_for_status()
        return r.json(), None
    except httpx.HTTPStatusError as exc:
        msg = f"HTTP {exc.response.status_code} for POST {url}"
        logger.warning(msg)
        return None, msg
    except Exception as exc:
        msg = f"{type(exc).__name__}: {exc} (POST {url})"
        logger.warning(msg)
        return None, msg