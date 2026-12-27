"""Shared cooldown after HTTP 429 so scans stop hammering a limited host."""

from __future__ import annotations

import time
from urllib.parse import urlparse

_COOLDOWN_UNTIL: dict[str, float] = {}
_DEFAULT_COOLDOWN_S = 90.0


def host_of(url: str) -> str:
    return (urlparse(url).netloc or url).lower()


def note_rate_limit(url: str, retry_after: str | None = None) -> float:
    wait = _DEFAULT_COOLDOWN_S
    if retry_after and str(retry_after).isdigit():
        wait = max(15.0, min(300.0, float(retry_after)))
    until = time.time() + wait
    host = host_of(url)
    _COOLDOWN_UNTIL[host] = max(_COOLDOWN_UNTIL.get(host, 0.0), until)
    return wait


def cooldown_remaining(url: str) -> float:
    until = _COOLDOWN_UNTIL.get(host_of(url), 0.0)
    return max(0.0, until - time.time())


def is_cooling_down(url: str) -> bool:
    return cooldown_remaining(url) > 0


def clear_cooldowns() -> None:
    _COOLDOWN_UNTIL.clear()
