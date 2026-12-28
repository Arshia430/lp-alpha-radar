"""DeFi opportunity category classification (V3)."""

from __future__ import annotations

from typing import Any

CATEGORY_CLMM = "CLMM / DEX"
CATEGORY_YIELD = "Yield & Vaults"
CATEGORY_LENDING = "Lending & Stables"

CLMM_KEYWORDS: tuple[str, ...] = (
    "uniswap",
    "aerodrome",
    "velodrome",
    "slipstream",
    "projectx",
    "project-x",
    "nest",
    "hyperswap",
    "kittenswap",
    "hybra",
    "ultrasolid",
    "pharaoh",
    "blackhole",
    "shadow",
    "pancakeswap",
    "camelot",
    "ramses",
    "swapx",
    "curve",
    "fluid",
    "raydium",
    "orca",
    "meteora",
)

YIELD_KEYWORDS: tuple[str, ...] = (
    "pendle",
    "beefy",
    "gmx",
    "yearn",
    "gains",
    "equilibria",
    "penpie",
)

LENDING_KEYWORDS: tuple[str, ...] = (
    "aave",
    "morpho",
    "liquity",
    "bold",
    "inverse",
    "sdola",
    "savings",
    "scrvusd",
    "spark",
    "kamino",
)


def _blob(pool: dict[str, Any]) -> str:
    """Protocol and pool type only. Pair names contain token symbols such as AAVE."""
    return " ".join(
        [
            str(pool.get("dex") or ""),
            str(pool.get("protocol") or ""),
            str(pool.get("vfat_protocol_id") or ""),
            str(pool.get("vfat_farm_type") or ""),
            str(pool.get("replay_farm_type") or ""),
            str(pool.get("project") or ""),
            str(pool.get("source") or ""),
            str(pool.get("pool_meta") or ""),
        ]
    ).lower()


def classify_category(pool: dict[str, Any]) -> str:
    if pool.get("category"):
        return str(pool["category"])
    b = _blob(pool)
    if any(k in b for k in LENDING_KEYWORDS):
        return CATEGORY_LENDING
    if any(k in b for k in YIELD_KEYWORDS):
        return CATEGORY_YIELD
    if any(k in b for k in CLMM_KEYWORDS):
        return CATEGORY_CLMM
    src = str(pool.get("source") or "")
    if src == "geckoterminal":
        return CATEGORY_CLMM
    return CATEGORY_YIELD


def protocol_matches_v3(pool: dict[str, Any]) -> bool:
    b = _blob(pool)
    keys = CLMM_KEYWORDS + YIELD_KEYWORDS + LENDING_KEYWORDS
    return any(k in b for k in keys)