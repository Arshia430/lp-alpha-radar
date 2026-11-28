#!/usr/bin/env python3
"""Fast live verification gate (<30s) — run before deploy."""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

from app.clients.http_client import close_client, get_client
from app.core.categories import CATEGORY_CLMM
from app.core.validators import is_valid_pool_contract
from app.scanner import scan_all_with_status

GECKO_POOL_RE = re.compile(
    r"^https://www\.geckoterminal\.com/(?P<net>[^/]+)/pools/(?P<addr>.+)$"
)
HTTP_TIMEOUT = 4.0
GECKO_SAMPLE = 2
GECKO_GAP_S = 1.0


def _gecko_api_path(url: str) -> tuple[str, str] | None:
    m = GECKO_POOL_RE.match(url.strip())
    if not m:
        return None
    return m.group("net"), m.group("addr")


async def _http_status(url: str) -> int | None:
    try:
        client = await get_client()
        r = await client.get(url, follow_redirects=True, timeout=HTTP_TIMEOUT)
        return r.status_code
    except Exception:
        return None


async def _gecko_pool_status(net: str, addr: str) -> int | None:
    api = f"https://api.geckoterminal.com/api/v2/networks/{net}/pools/{addr}"
    try:
        client = await get_client()
        r = await client.get(api, timeout=HTTP_TIMEOUT)
        if r.status_code == 429:
            await asyncio.sleep(GECKO_GAP_S)
            r = await client.get(api, timeout=HTTP_TIMEOUT)
        return r.status_code
    except Exception:
        return None


def _short(s: str | None, n: int = 42) -> str:
    if not s:
        return "—"
    s = str(s)
    return s if len(s) <= n else s[: n - 3] + "..."


async def main() -> int:
    print("=== lp-alpha-radar V3.6 fast verification ===\n")
    try:
        pools, status = await asyncio.wait_for(
            scan_all_with_status(fast=True, verify_gate=True),
            timeout=26.0,
        )
    except asyncio.TimeoutError:
        pools, status = [], {"timeout": {"error": "scan >26s"}}

    errors: list[str] = []

    if len(pools) < 5:
        errors.append(f"Expected >= 5 pools, got {len(pools)}")

    clmm = [p for p in pools if (p.get("category") or "") == CATEGORY_CLMM]
    clmm_addrs_bad = [
        p for p in clmm if not is_valid_pool_contract(str(p.get("chain") or ""), p.get("pool_address"))
    ]
    if clmm_addrs_bad:
        errors.append(f"CLMM pools with invalid pool_address: {len(clmm_addrs_bad)}")

    gecko_samples = [
        p for p in pools if p.get("geckoterminal_url") and p.get("geckoterminal_verified")
    ][:GECKO_SAMPLE]

    for p in gecko_samples:
        url = str(p["geckoterminal_url"])
        parsed = _gecko_api_path(url)
        if not parsed:
            errors.append(f"Bad gecko URL shape: {url}")
            continue
        net, addr = parsed
        code = await _gecko_pool_status(net, addr)
        if code == 404:
            errors.append(f"Gecko API 404 for {url}")
        await asyncio.sleep(GECKO_GAP_S)

    link_checks: list[tuple[str, str]] = []
    for p in pools[:6]:
        u = p.get("direct_pool_url")
        if u:
            link_checks.append(("direct_pool_url", str(u)))
            break
    if link_checks:
        _, url = link_checks[0]
        code = await _http_status(url)
        if code == 404:
            errors.append(f"HTTP 404 direct_pool_url {urlparse(url).netloc}")

    samples = sorted(clmm, key=lambda x: float(x.get("tvl_usd") or 0), reverse=True)[:5]
    table_rows: list[list[str]] = []
    for p in samples:
        table_rows.append(
            [
                _short(p.get("name"), 24),
                str(p.get("chain")),
                _short(p.get("dex"), 18),
                _short(p.get("pool_address"), 20),
                _short(p.get("direct_pool_url"), 36),
                _short(p.get("vfat_url"), 28),
                _short(p.get("geckoterminal_url"), 36),
                "OK",
            ]
        )

    headers = [
        "Pair",
        "Chain",
        "DEX",
        "pool_address",
        "direct_pool_url",
        "vfat_url",
        "geckoterminal_url",
        "Status",
    ]
    widths = [max(len(h), max((len(r[i]) for r in table_rows), default=0)) for i, h in enumerate(headers)]
    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"

    def fmt_row(cells: list[str]) -> str:
        return "|" + "|".join(f" {c.ljust(widths[i])} " for i, c in enumerate(cells)) + "|"

    print(sep)
    print(fmt_row(headers))
    print(sep)
    for r in table_rows:
        print(fmt_row(r))
    print(sep)

    chains = sorted({str(p.get("chain") or "") for p in pools if p.get("chain")})
    print(f"\nPools: {len(pools)} | CLMM: {len(clmm)} | Chains: {', '.join(chains[:20])}")
    print(f"Gecko samples checked: {len(gecko_samples)} | fast scan sources: {status}")

    if errors:
        print("\nFAILED:")
        for e in errors:
            print(f"  - {e}")
        await close_client()
        return 1

    print("\nPASSED: contracts valid, no Gecko/HTTP 404 on quick sample.")
    await close_client()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))