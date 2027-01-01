"""Pool contract URLs, wash-trade detection, metadata merge helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.core.categories import CATEGORY_CLMM, CATEGORY_LENDING, CATEGORY_YIELD
from app.core.validators import is_valid_evm_address, is_valid_pool_contract, is_valid_solana_address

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
    "monad": "monad",
    "sui": "sui",
}

UNISWAP_CHAIN: dict[str, str] = {
    "eth": "ethereum",
    "ethereum": "ethereum",
    "base": "base",
    "arbitrum": "arbitrum",
    "avax": "avalanche",
    "optimism": "optimism",
    "unichain": "unichain",
    "bsc": "bnb",
}

PCS_CHAIN: dict[str, str] = {
    "bsc": "bsc",
    "base": "base",
    "arbitrum": "arbitrum",
    "eth": "ethereum",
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
    "polygon": "https://polygonscan.com/address/{addr}",
    "robinhood": "https://robinhoodchain.blockscout.com/address/{addr}",
    "ink": "https://explorer.inkonchain.com/address/{addr}",
    "mantle": "https://mantlescan.xyz/address/{addr}",
    "celo": "https://celoscan.io/address/{addr}",
    "linea": "https://lineascan.build/address/{addr}",
    "scroll": "https://scrollscan.com/address/{addr}",
    "berachain": "https://berascan.com/address/{addr}",
}


def explorer_url(chain: str, address: str) -> str | None:
    if not is_valid_evm_address(address):
        return None
    tpl = EXPLORER_BASE.get(chain.lower())
    if not tpl:
        return None
    return tpl.format(addr=address)


def dexscreener_url(chain: str, pool_address: str) -> str | None:
    if not is_valid_pool_contract(chain, pool_address):
        return None
    slug = DEXSCREENER_CHAIN.get(chain.lower(), chain.lower())
    return f"https://dexscreener.com/{slug}/{pool_address}"


def defillama_yield_url(pool_uuid: str | None) -> str | None:
    if not pool_uuid or not str(pool_uuid).strip():
        return None
    pid = str(pool_uuid).strip()
    return f"https://defillama.com/yields/pool/{pid}"


def direct_pool_url(pool: dict[str, Any]) -> str | None:
    """Deep link using exact dex_id + verified pool_address."""
    dex = str(pool.get("dex_id") or pool.get("dex") or "").lower()
    chain = str(pool.get("chain") or pool.get("gecko_network") or "").lower()
    addr = str(pool.get("pool_address") or "")
    t0 = str(pool.get("token0_address") or pool.get("token0_symbol") or pool.get("token0") or "")
    category = pool.get("category") or CATEGORY_CLMM
    llid = pool.get("defillama_pool_id")

    if category in (CATEGORY_YIELD, CATEGORY_LENDING):
        if "pendle" in dex:
            return "https://app.pendle.finance/trade/markets"
        if "gmx" in dex:
            return "https://app.gmx.io/#/pools"
        if "beefy" in dex:
            return "https://app.beefy.com/"
        if "aave" in dex:
            return "https://app.aave.com/"
        if "morpho" in dex:
            return "https://app.morpho.org/"
        if "curve" in dex:
            return f"https://www.curve.finance/dex/{chain}/pools/"
        return defillama_yield_url(llid)

    if not is_valid_pool_contract(chain, addr):
        return defillama_yield_url(llid) or pool.get("dexscreener_url")

    if "uniswap" in dex:
        uni = UNISWAP_CHAIN.get(chain, chain)
        return f"https://app.uniswap.org/explore/pools/{uni}/{addr}"
    if "aerodrome" in dex:
        return f"https://aerodrome.finance/liquidity?query={addr}"
    if "velodrome" in dex:
        return f"https://velodrome.finance/liquidity?query={addr}"
    if "pancake" in dex:
        pcs = PCS_CHAIN.get(chain, chain)
        return f"https://pancakeswap.finance/liquidity/pool/{pcs}/{addr}"
    if "raydium" in dex:
        return f"https://raydium.io/clmm/pools/?search={addr}"
    if "meteora" in dex:
        return f"https://app.meteora.ag/dlmm/{addr}"
    if "orca" in dex and t0:
        return f"https://www.orca.so/pools?tokens={t0}"
    if any(k in dex for k in ("projectx", "hyperswap", "kittenswap", "pharaoh", "shadow", "camelot", "ramses")):
        if pool.get("dexscreener_url"):
            return pool["dexscreener_url"]
    return pool.get("dexscreener_url")


def build_verified_links(pool: dict[str, Any]) -> dict[str, Any]:
    """Attach verified URLs; null out unverified contract links."""
    category = pool.get("category") or CATEGORY_CLMM
    chain = str(pool.get("chain") or "")
    addr = pool.get("pool_address")
    verified_contract = is_valid_pool_contract(chain, addr)

    if category in (CATEGORY_YIELD, CATEGORY_LENDING):
        pool["pool_address"] = None
        pool["explorer_url"] = None
        pool["dexscreener_url"] = None
        pool["geckoterminal_url"] = None
        pool["contract_verified"] = False
    else:
        if not verified_contract:
            pool["pool_address"] = None
            pool["explorer_url"] = None
            pool["dexscreener_url"] = pool.get("dexscreener_url") if pool.get("dexscreener_verified") else None
            if not pool.get("geckoterminal_verified"):
                pool["geckoterminal_url"] = None
        else:
            pool["explorer_url"] = explorer_url(chain, str(addr)) if is_valid_evm_address(str(addr)) else None
            if not pool.get("dexscreener_url"):
                pool["dexscreener_url"] = dexscreener_url(chain, str(addr))
        pool["contract_verified"] = verified_contract

    pool["direct_pool_url"] = direct_pool_url(pool)
    if not pool.get("vfat_supported") or not pool.get("vfat_url"):
        pool["vfat_url"] = None
    return pool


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
        "geckoterminal_verified",
    ):
        if record.get(key):
            score += 1
    if record.get("source") == "geckoterminal":
        score += 3
    return score


def _yield_rank(source: str | None) -> int:
    return {"vfat": 3, "defillama": 2, "dexscreener": 1, "geckoterminal": 0}.get(source or "", 0)


def merge_pool_records(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Merge two pool dicts. Measured vfat/DefiLlama yields beat a Gecko estimate."""
    if richness_score(b) > richness_score(a):
        a, b = b, a
    a0 = str(a.get("token0_address") or "").lower()
    a1 = str(a.get("token1_address") or "").lower()
    b0 = str(b.get("token0_address") or "").lower()
    b1 = str(b.get("token1_address") or "").lower()
    if a0 and a1 and b0 == a1 and b1 == a0:
        b = dict(b)
        for left, right in (
            ("token0_address", "token1_address"),
            ("token0_symbol", "token1_symbol"),
            ("token0", "token1"),
            ("token0_price_usd", "token1_price_usd"),
        ):
            b[left], b[right] = b.get(right), b.get(left)
        if b.get("fee_band_min_pct") is not None and b.get("fee_band_max_pct") is not None:
            fee_min = float(b["fee_band_min_pct"]) / 100.0
            fee_max = float(b["fee_band_max_pct"]) / 100.0
            if fee_min > -0.999 and fee_max > -0.999:
                b["fee_band_min_pct"] = (1.0 / (1.0 + fee_max) - 1.0) * 100.0
                b["fee_band_max_pct"] = (1.0 / (1.0 + fee_min) - 1.0) * 100.0
        if b.get("apr_band_min_pct") is not None and b.get("apr_band_max_pct") is not None:
            old_min = float(b["apr_band_min_pct"]) / 100.0
            old_max = float(b["apr_band_max_pct"]) / 100.0
            if old_min > -0.999 and old_max > -0.999:
                b["apr_band_min_pct"] = (1.0 / (1.0 + old_max) - 1.0) * 100.0
                b["apr_band_max_pct"] = (1.0 / (1.0 + old_min) - 1.0) * 100.0
    out = dict(a)
    for k, v in b.items():
        if v is None or v == "" or (v == 0 and k != "fee_prior_week_apr"):
            continue
        if k == "geckoterminal_url" and not b.get("geckoterminal_verified"):
            continue
        if k == "fee_prior_week_apr" and k in out and out[k] == 0:
            continue
        if k not in out or out[k] in (None, "", 0, False, []):
            out[k] = v
        elif k == "sources":
            out[k] = list(set((out.get(k) or []) + (v if isinstance(v, list) else [v])))
        elif k in ("tvl_usd", "vol_24h_usd"):
            out[k] = max(float(out[k] or 0), float(v or 0))
        elif k == "underlying_tokens" and isinstance(v, list):
            existing = out.get("underlying_tokens") or []
            out[k] = list({*existing, *v})
    ra, rb = _yield_rank(a.get("source")), _yield_rank(b.get("source"))
    exclusive = bool(
        a.get("routes_exclusive")
        or b.get("routes_exclusive")
        or a.get("gauge_only")
        or b.get("gauge_only")
        or (
            (float(a.get("gauge_reward_apr") or a.get("reward_apr") or 0) > 0)
            and (float(b.get("direct_fee_apr") or b.get("fee_apr") or 0) > 0)
            and {a.get("source"), b.get("source")} == {"vfat", "geckoterminal"}
        )
        or (
            (float(b.get("gauge_reward_apr") or b.get("reward_apr") or 0) > 0)
            and (float(a.get("direct_fee_apr") or a.get("fee_apr") or 0) > 0)
            and {a.get("source"), b.get("source")} == {"vfat", "geckoterminal"}
        )
    )
    for field in ("fee_apr", "reward_apr", "apy_base", "apy_reward", "direct_fee_apr", "gauge_reward_apr"):
        va, vb = float(a.get(field) or 0), float(b.get(field) or 0)
        if exclusive and field in ("fee_apr", "apy_base", "direct_fee_apr"):
            # Keep measured VFAT fee APR. Do not fill a missing VFAT fee with a Gecko estimate.
            vfat_fee = None
            if a.get("source") == "vfat" or a.get("fee_source") == "vfat":
                vfat_fee = float(a.get(field) or a.get("direct_fee_apr") or a.get("fee_apr") or 0)
            if b.get("source") == "vfat" or b.get("fee_source") == "vfat":
                other_fee = float(b.get(field) or b.get("direct_fee_apr") or b.get("fee_apr") or 0)
                vfat_fee = other_fee if vfat_fee is None else max(vfat_fee, other_fee)
            if vfat_fee is not None:
                out[field] = vfat_fee
                continue
        if rb == ra:
            out[field] = max(va, vb)
            continue
        preferred, other = (vb, va) if rb > ra else (va, vb)
        out[field] = preferred if preferred > 0 else other
    winner = b if rb > ra else a
    if exclusive and (a.get("source") == "vfat" or b.get("source") == "vfat"):
        out["fee_source"] = "vfat"
        out["fee_estimated"] = bool((a if a.get("source") == "vfat" else b).get("fee_estimated"))
        out["routes_exclusive"] = True
    elif float(winner.get("fee_apr") or 0) > 0 or float(winner.get("apy_base") or 0) > 0:
        out["fee_source"] = winner.get("fee_source") or winner.get("source")
        out["fee_estimated"] = bool(winner.get("fee_estimated"))
    src_a = a.get("source")
    src_b = b.get("source")
    sources = list({src_a, src_b} - {None})
    if out.get("sources"):
        sources = list(set(sources + out["sources"]))
    out["sources"] = sources
    if out.get("geckoterminal_verified"):
        out["geckoterminal_url"] = a.get("geckoterminal_url") or b.get("geckoterminal_url")
    for band_key in (
        "apr_band_min_pct",
        "apr_band_max_pct",
        "apr_band_width_pct",
        "apr_band_label",
        "apr_already_concentrated",
        "prior_week_apr",
        "yield_as_of",
        "replay_farm_type",
        "tick_spacing",
        "chain_id",
        "fee_income_source",
        "active_liquidity_usd",
        "volume_usd_7d",
        "vfat_farm_type",
        "vfat_protocol_id",
        "deposit_kind",
        "gauge_unverified",
    ):
        if out.get(band_key) in (None, "", 0, False) and (b.get(band_key) not in (None, "") or a.get(band_key) not in (None, "")):
            out[band_key] = b.get(band_key) if b.get(band_key) not in (None, "") else a.get(band_key)
    return out


def infer_quote_ticker(token0: str, token1: str, pair_type: str) -> str:
    from app.config import perp_ticker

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
        measured = str(pool.get("fee_source") or pool.get("source") or "") in ("defillama", "vfat")
        if vol < VOL_MIN_CLMM_USD and not measured:
            return False
        return True
    if category in (CATEGORY_YIELD, CATEGORY_LENDING):
        if tvl < TVL_MIN_LENDING_USD:
            return False
        if eff < MIN_EFFECTIVE_APR_LENDING:
            return False
        return True
    return tvl >= TVL_TRAP_MIN