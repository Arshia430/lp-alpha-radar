"""Pool contract URLs, wash-trade detection, metadata merge helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.core.categories import CATEGORY_CLMM, CATEGORY_LENDING, CATEGORY_YIELD

DEXSCREENER_CHAIN: dict[str, str] = {
    "hyperevm": "hyperevm",
    "base": "base",
    "arbitrum": "arbitrum",
    "avax": "avalanche",
    "eth": "ethereum",
    "ethereum": "ethereum",
    "sonic": "sonic",
    "unichain": "unichain",
    "optimism": "optimism",
    "solana": "solana",
    "bsc": "bsc",
    "berachain": "berachain",
}

UNISWAP_CHAIN: dict[str, str] = {
    "eth": "ethereum",
    "ethereum": "ethereum",
    "base": "base",
    "arbitrum": "arbitrum",
    "avax": "avalanche",
    "optimism": "optimism",
    "unichain": "unichain",
    "bsc": "bsc",
}

EXPLORER_BASE: dict[str, str] = {
    "hyperevm": "https://hyperevmscan.io/address/{addr}",
    "base": "https://basescan.org/address/{addr}",
    "arbitrum": "https://arbiscan.io/address/{addr}",
    "avax": "https://snowtrace.io/address/{addr}",
    "eth": "https://etherscan.io/address/{addr}",
    "optimism": "https://optimistic.etherscan.io/address/{addr}",
    "bsc": "https://bscscan.com/address/{addr}",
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


def direct_pool_url(pool: dict[str, Any]) -> str | None:
    """Deep link to open the pool/vault in its native UI."""
    dex = str(pool.get("dex") or "").lower()
    name = str(pool.get("name") or "").lower()
    chain = str(pool.get("chain") or "").lower()
    addr = str(pool.get("pool_address") or "")
    t0 = str(pool.get("token0_symbol") or pool.get("token0") or "")
    blob = f"{dex} {name}"

    if "uniswap" in blob and addr.startswith("0x"):
        uni = UNISWAP_CHAIN.get(chain, chain)
        return f"https://app.uniswap.org/explore/pools/{uni}/{addr}"
    if "aerodrome" in blob:
        if addr.startswith("0x"):
            return f"https://aerodrome.finance/deposit?pool={addr}"
        return f"https://aerodrome.finance/liquidity?query={t0}"
    if "velodrome" in blob:
        return f"https://velodrome.finance/liquidity?query={t0}"
    if "pancake" in blob:
        return "https://pancakeswap.finance/liquidity/pools"
    if "raydium" in blob:
        q = addr if addr else t0
        return f"https://raydium.io/clmm/pools/?search={q}"
    if "meteora" in blob and addr:
        return f"https://app.meteora.ag/dlmm/{addr}"
    if "orca" in blob:
        return f"https://www.orca.so/pools?tokens={t0}"
    if "pendle" in blob:
        return "https://app.pendle.finance/trade/markets"
    if "gmx" in blob:
        return "https://app.gmx.io/#/pools"
    if "beefy" in blob:
        return "https://app.beefy.com/"
    if "aave" in blob:
        return "https://app.aave.com/"
    if "morpho" in blob:
        return "https://app.morpho.org/"
    if "curve" in blob:
        return f"https://www.curve.finance/dex/{chain}/pools/"
    ds = pool.get("dexscreener_url") or dexscreener_url(chain, addr)
    if ds:
        return ds
    gt = pool.get("geckoterminal_url") or geckoterminal_url(chain, addr)
    return gt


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
    t1p = perp_ticker(token1)
    if pair_type == "volatile_volatile":
        return t1p or token1 or "USD"
    return "USD"


def live_ratio_price(base_mark: float, quote_mark: float, fallback: float = 0.0) -> float:
    if quote_mark > 0 and base_mark > 0:
        return base_mark / quote_mark
    return fallback


def passes_phantom_filter(pool: dict[str, Any], category: str) -> bool:
    from app.config import (
        MIN_EFFECTIVE_APR_LENDING,
        TVL_MIN_LENDING_USD,
        TVL_TRAP_MIN,
        VOL_MIN_CLMM_USD,
        effective_apr_for_pool,
    )

    tvl = float(pool.get("tvl_usd") or 0)
    vol = float(pool.get("vol_24h_usd") or 0)
    eff = effective_apr_for_pool(pool)
    if category == CATEGORY_CLMM:
        if tvl < TVL_TRAP_MIN:
            return False
        if vol > 0 and vol < VOL_MIN_CLMM_USD:
            return False
        if pool.get("source") == "geckoterminal" and vol < VOL_MIN_CLMM_USD:
            return False
        return True
    if category in (CATEGORY_YIELD, CATEGORY_LENDING):
        if tvl < TVL_MIN_LENDING_USD:
            return False
        if eff < MIN_EFFECTIVE_APR_LENDING:
            return False
        return True
    return tvl >= TVL_TRAP_MIN