"""Shared httpx client with optional PROXY_URL."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx

logger = logging.getLogger("lp_alpha.http")


def _safe_url(url: str) -> str:
    from app.privacy import redact_text

    return redact_text(url)


def _cooldown_error(url: str) -> str | None:
    from app.clients.rate_limit import cooldown_remaining, host_of

    left = cooldown_remaining(url)
    if left <= 0:
        return None
    return f"HTTP 429 cooldown {int(left)}s for {host_of(url)}"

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


async def safe_get_json_detail(
    url: str,
    *,
    retries: int = 1,
    backoff_s: float = 1.5,
    timeout_s: float = 25.0,
) -> tuple[Any | None, str | None]:
    cooling = _cooldown_error(url)
    if cooling:
        return None, cooling
    last_msg: str | None = None
    for attempt in range(max(1, retries)):
        try:
            client = await get_client()
            r = await client.get(url, timeout=httpx.Timeout(timeout_s, connect=10.0))
            if r.status_code == 429:
                from app.clients.rate_limit import note_rate_limit

                note_rate_limit(url, r.headers.get("Retry-After"))
                last_msg = f"HTTP 429 for {_safe_url(url)}"
                logger.warning(last_msg)
                return None, last_msg
            r.raise_for_status()
            return r.json(), None
        except httpx.HTTPStatusError as exc:
            last_msg = f"HTTP {exc.response.status_code} for {_safe_url(url)}"
            if exc.response.status_code == 429:
                from app.clients.rate_limit import note_rate_limit

                note_rate_limit(url, exc.response.headers.get("Retry-After"))
                logger.warning(last_msg)
                return None, last_msg
            logger.warning(last_msg)
            return None, last_msg
        except Exception as exc:
            last_msg = f"{type(exc).__name__}: {_safe_url(str(exc))} ({_safe_url(url)})"
            if attempt + 1 < retries:
                await asyncio.sleep(backoff_s * (2**attempt))
                continue
            logger.warning(last_msg)
            return None, last_msg
    return None, last_msg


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
        msg = f"HTTP {exc.response.status_code} for POST {_safe_url(url)}"
        logger.warning(msg)
        return None, msg
    except Exception as exc:
        msg = f"{type(exc).__name__}: {_safe_url(str(exc))} (POST {_safe_url(url)})"
        logger.warning(msg)
        return None, msg