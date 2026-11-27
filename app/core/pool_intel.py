"""Pool contract URLs, wash-trade detection, metadata merge helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

DEXSCREENER_CHAIN: dict[str, str] = {
    "hyperevm": "hyperevm",
    "base": "base",
    "arbitrum": "arbitrum",
    "avax": "avalanche",
    "sonic": "sonic",
    "unichain": "unichain",
}

EXPLORER_BASE: dict[str, str] = {
    "hyperevm": "https://hyperevmscan.io/address/{addr}",
    "base": "https://basescan.org/address/{addr}",
    "arbitrum": "https://arbiscan.io/address/{addr}",
    "avax": "https://snowtrace.io/address/{addr}",
    "sonic": "https://sonicscan.org/address/{addr}",
    "unichain": "https://uniscan.xyz/address/{addr}",
}


def explorer_url(chain: str, address: str) -> str | None:
    if not address or not address.startswith("0x"):
        return None
    tpl = EXPLORER_BASE.get(chain.lower())
    if not tpl:
        return None
    return tpl.format(addr=address)


def dexscreener_url(chain: str, pool_address: str) -> str | None:
    if not pool_address or not pool_address.startswith("0x"):
        return None
    slug = DEXSCREENER_CHAIN.get(chain.lower(), chain.lower())
    return f"https://dexscreener.com/{slug}/{pool_address}"


def geckoterminal_url(chain: str, pool_address: str) -> str | None:
    if not pool_address:
        return None
    return f"https://www.geckoterminal.com/{chain.lower()}/pools/{pool_address}"


VFAT_URL = "https://vfat.io/yield"


def wash_trade_flag(
    buys_24h: int,
    sells_24h: int,
    buyers_24h: int,
    sellers_24h: int,
) -> bool:
    tx = buys_24h + sells_24h
    uniq = buyers_24h + sellers_24h
    return tx > 100 and uniq < 15


def truncate_address(addr: str, head: int = 4, tail: int = 4) -> str:
    if not addr or len(addr) < head + tail + 2:
        return addr or ""
    return f"{addr[: head + 2]}...{addr[-tail:]}"


def pool_age_days(created_at: str | None) -> float | None:
    if not created_at:
        return None
    try:
        raw = created_at.replace("Z", "+00:00")
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - dt
        return max(0.0, delta.total_seconds() / 86400.0)
    except (ValueError, TypeError):
        return None


def richness_score(record: dict[str, Any]) -> int:
    score = 0
    for key in (
        "token0_address",
        "token1_address",
        "token0_verified",
        "token1_verified",
        "pool_created_at",
        "buys_24h",
        "explorer_url",
        "underlying_tokens",
    ):
        if record.get(key):
            score += 1
    if record.get("source") == "geckoterminal":
        score += 3
    return score


def merge_pool_records(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Merge two pool dicts, keeping the richest contract metadata."""
    if richness_score(b) > richness_score(a):
        a, b = b, a
    out = dict(a)
    for k, v in b.items():
        if v is None or v == "" or v == 0:
            continue
        if k not in out or out[k] in (None, "", 0, False, []):
            out[k] = v
        elif k == "sources":
            out[k] = list(set((out.get(k) or []) + (v if isinstance(v, list) else [v])))
        elif k in ("tvl_usd", "vol_24h_usd", "fee_apr", "reward_apr"):
            out[k] = max(float(out[k] or 0), float(v or 0))
        elif k == "underlying_tokens" and isinstance(v, list):
            existing = out.get("underlying_tokens") or []
            out[k] = list({*existing, *v})
    src_a = a.get("source")
    src_b = b.get("source")
    sources = list({src_a, src_b} - {None})
    if out.get("sources"):
        sources = list(set(sources + out["sources"]))
    out["sources"] = sources
    return out


def infer_quote_ticker(token0: str, token1: str, pair_type: str) -> str:
    from app.config import is_stable, perp_ticker

    if pair_type == "volatile_stable":
        return "USD"
    t0p = perp_ticker(token0)
    t1p = perp_ticker(token1)
    if pair_type == "volatile_volatile":
        return t1p or token1 or "USD"
    return "USD"


def live_ratio_price(base_mark: float, quote_mark: float, fallback: float = 0.0) -> float:
    if quote_mark > 0 and base_mark > 0:
        return base_mark / quote_mark
    return fallback