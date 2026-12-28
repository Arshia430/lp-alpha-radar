"""DexScreener live pair verification and URL resolution."""

from __future__ import annotations

import asyncio
from typing import Any

from app.clients.http_client import safe_get_json_detail
from app.core.pool_intel import DEXSCREENER_CHAIN
from app.core.categories import CATEGORY_CLMM, classify_category
from app.config import TVL_TRAP_MIN, VOL_MIN_CLMM_USD, parse_fee_tier_detailed
from app.core.validators import is_valid_pool_contract, sanitize_pool_address

_SEM = asyncio.Semaphore(4)
_DS_CHAIN_ALIASES: dict[str, set[str]] = {
    "hyperevm": {"hyperevm", "hyperliquid"},
    "monad": {"monad"},
    "avax": {"avalanche", "avax"},
    "eth": {"ethereum", "eth"},
}


async def fetch_pair(chain: str, pair_address: str) -> dict[str, Any] | None:
    ds_chain = DEXSCREENER_CHAIN.get(chain.lower(), chain.lower())
    url = f"https://api.dexscreener.com/latest/dex/pairs/{ds_chain}/{pair_address}"
    async with _SEM:
        data, err = await safe_get_json_detail(url)
    if err or not data or not isinstance(data, dict):
        return None
    pairs = data.get("pairs") or data.get("pair")
    if isinstance(pairs, dict):
        pairs = [pairs]
    if not pairs:
        return None
    return pairs[0] if isinstance(pairs, list) else None


async def resolve_pool(pool: dict[str, Any]) -> dict[str, Any]:
    """Enrich pool with verified DexScreener data when possible."""
    chain = str(pool.get("chain") or "")
    addr = sanitize_pool_address(chain, pool.get("pool_address"))
    if addr:
        pair = await fetch_pair(chain, addr)
        if pair:
            return _apply_pair(pool, pair, addr)
    t0 = pool.get("token0_address") or ""
    t1 = pool.get("token1_address") or ""
    if t0 and t1:
        ds_chain = DEXSCREENER_CHAIN.get(chain.lower(), chain.lower())
        url = f"https://api.dexscreener.com/latest/dex/tokens/{t0},{t1}"
        async with _SEM:
            data, err = await safe_get_json_detail(url)
        if not err and isinstance(data, dict):
            pairs = data.get("pairs") or []
            matched = []
            want = {str(t0).lower(), str(t1).lower()}
            for pair in pairs if isinstance(pairs, list) else []:
                if not isinstance(pair, dict):
                    continue
                if not _chain_matches(chain, str(pair.get("chainId") or "")):
                    continue
                base = str((pair.get("baseToken") or {}).get("address") or "").lower()
                quote = str((pair.get("quoteToken") or {}).get("address") or "").lower()
                if {base, quote} != want:
                    continue
                matched.append(pair)
            if matched:
                best = max(matched, key=lambda x: float((x.get("liquidity") or {}).get("usd") or 0))
                paddr = best.get("pairAddress") or ""
                if is_valid_pool_contract(chain, paddr):
                    return _apply_pair(pool, best, paddr)
    return pool


def _apply_pair(pool: dict[str, Any], pair: dict[str, Any], addr: str) -> dict[str, Any]:
    out = dict(pool)
    chain = str(pool.get("chain") or "")
    ds_chain = DEXSCREENER_CHAIN.get(chain.lower(), chain.lower())
    out["pool_address"] = addr
    out["dex"] = pair.get("dexId") or out.get("dex")
    liq = float((pair.get("liquidity") or {}).get("usd") or 0)
    vol = float((pair.get("volume") or {}).get("h24") or 0)
    if liq > float(out.get("tvl_usd") or 0):
        out["tvl_usd"] = liq
    if vol > float(out.get("vol_24h_usd") or 0):
        out["vol_24h_usd"] = vol
    out["dexscreener_url"] = f"https://dexscreener.com/{ds_chain}/{addr}"
    out["dexscreener_verified"] = True
    base = pair.get("baseToken") or {}
    quote = pair.get("quoteToken") or {}
    if base.get("address"):
        out["token0_address"] = base["address"]
        if base.get("symbol"):
            out["token0_symbol"] = str(base["symbol"]).upper()
            out["token0"] = out["token0_symbol"]
    if quote.get("address"):
        out["token1_address"] = quote["address"]
        if quote.get("symbol"):
            out["token1_symbol"] = str(quote["symbol"]).upper()
            out["token1"] = out["token1_symbol"]
    price_usd = pair.get("priceUsd")
    try:
        if price_usd and out.get("token1_symbol"):
            out["token0_price_usd"] = float(price_usd)
    except (TypeError, ValueError):
        pass
    return out


def _chain_slug(chain_id: str) -> str:
    cid = str(chain_id or "").lower()
    aliases = {
        "ethereum": "eth",
        "avalanche": "avax",
        "hyperliquid": "hyperevm",
        "binance": "bsc",
        "bnb": "bsc",
    }
    if cid in aliases:
        return aliases[cid]
    for slug, ds in DEXSCREENER_CHAIN.items():
        if ds == cid or slug == cid:
            return "eth" if slug == "ethereum" else slug
    return cid


def _fee_apr_from_pair(pair: dict[str, Any], name: str, tvl: float, vol: float) -> tuple[float, float, bool]:
    labels = pair.get("labels") or []
    blob = " ".join(str(x) for x in labels) + " " + name
    fee_dec, estimated = parse_fee_tier_detailed(blob)
    if estimated or tvl <= 0 or vol <= 0:
        return 0.0, fee_dec, True
    fee_apr = (vol * fee_dec / tvl) * 365 * 100
    return fee_apr, fee_dec, False


def _record_from_pair(pair: dict[str, Any], chain: str) -> dict[str, Any]:
    addr = str(pair.get("pairAddress") or "")
    if not is_valid_pool_contract(chain, addr):
        return {}
    dex = str(pair.get("dexId") or "unknown")
    base = pair.get("baseToken") or {}
    quote = pair.get("quoteToken") or {}
    ds_chain = DEXSCREENER_CHAIN.get(chain.lower(), chain.lower())
    liq = float((pair.get("liquidity") or {}).get("usd") or 0)
    vol = float((pair.get("volume") or {}).get("h24") or 0)
    sym = f"{base.get('symbol', '?')}/{quote.get('symbol', '?')}"
    name = str(pair.get("pairName") or sym)
    fee_apr, fee_dec, fee_estimated = _fee_apr_from_pair(pair, name, liq, vol)
    return {
        "source": "dexscreener",
        "pool_id": f"ds:{chain}:{addr.lower() if addr.startswith('0x') else addr}",
        "chain": chain,
        "dex": dex,
        "dex_id": dex,
        "category": CATEGORY_CLMM,
        "name": name,
        "token0": (base.get("symbol") or "?").upper(),
        "token1": (quote.get("symbol") or "?").upper(),
        "token0_symbol": (base.get("symbol") or "?").upper(),
        "token1_symbol": (quote.get("symbol") or "?").upper(),
        "token0_address": base.get("address") or "",
        "token1_address": quote.get("address") or "",
        "token0_verified": bool(base.get("address")),
        "token1_verified": bool(quote.get("address")),
        "pool_address": addr,
        "tvl_usd": liq,
        "vol_24h_usd": vol,
        "fee_tier": fee_dec,
        "fee_tier_pct": fee_dec * 100,
        "fee_estimated": fee_estimated,
        "fee_apr": round(fee_apr, 4),
        "apy_base": round(fee_apr, 4),
        "reward_apr": 0.0,
        "fee_source": "dexscreener" if fee_apr > 0 else None,
        "dexscreener_url": f"https://dexscreener.com/{ds_chain}/{addr}",
        "dexscreener_verified": True,
        "geckoterminal_url": None,
        "geckoterminal_verified": False,
        "outlier": False,
        "wash_trade_flag": False,
    }


def _chain_matches(chain: str, pair_chain_id: str) -> bool:
    cid = str(pair_chain_id or "").lower()
    want = {chain.lower(), DEXSCREENER_CHAIN.get(chain.lower(), chain).lower()}
    want |= _DS_CHAIN_ALIASES.get(chain.lower(), set())
    return cid in want


async def scan_chain_clmm(
    chain: str,
    queries: list[str],
    *,
    min_tvl_usd: float | None = None,
    min_vol_usd: float | None = None,
    max_pools: int = 25,
) -> list[dict[str, Any]]:
    """Discover high-liquidity CLMM pairs on a chain via DexScreener search."""
    floor_tvl = float(min_tvl_usd or TVL_TRAP_MIN)
    floor_vol = float(min_vol_usd or VOL_MIN_CLMM_USD)
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for q in queries:
        url = f"https://api.dexscreener.com/latest/dex/search?q={q}"
        async with _SEM:
            data, err = await safe_get_json_detail(url, retries=3, backoff_s=1.5)
        if err or not isinstance(data, dict):
            continue
        pairs = data.get("pairs") or []
        if not isinstance(pairs, list):
            continue
        for pair in pairs:
            if not isinstance(pair, dict):
                continue
            if not _chain_matches(chain, str(pair.get("chainId") or "")):
                continue
            addr = str(pair.get("pairAddress") or "")
            key = addr.lower() if addr.startswith("0x") else addr
            if not key or key in seen:
                continue
            liq = float((pair.get("liquidity") or {}).get("usd") or 0)
            vol = float((pair.get("volume") or {}).get("h24") or 0)
            if liq < floor_tvl or vol < floor_vol:
                continue
            rec = _record_from_pair(pair, chain)
            if not rec:
                continue
            seen.add(key)
            out.append(rec)
            if len(out) >= max_pools:
                return out
        await asyncio.sleep(0.35)
    return out


async def scan_global_clmm(queries: list[str], *, max_pools: int = 80) -> list[dict[str, Any]]:
    """Top CLMM pairs on every chain DexScreener returns, with fee APR when the tier is labeled."""
    floor_tvl = float(TVL_TRAP_MIN)
    floor_vol = float(VOL_MIN_CLMM_USD)
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for q in queries:
        url = f"https://api.dexscreener.com/latest/dex/search?q={q.replace(' ', '%20')}"
        async with _SEM:
            data, err = await safe_get_json_detail(url, retries=3, backoff_s=1.5)
        if err or not isinstance(data, dict):
            continue
        pairs = data.get("pairs") or []
        if not isinstance(pairs, list):
            continue
        for pair in pairs:
            if not isinstance(pair, dict):
                continue
            slug = _chain_slug(str(pair.get("chainId") or ""))
            addr = str(pair.get("pairAddress") or "")
            key = f"{slug}:{(addr.lower() if addr.startswith('0x') else addr)}"
            if not slug or not addr or key in seen:
                continue
            liq = float((pair.get("liquidity") or {}).get("usd") or 0)
            vol = float((pair.get("volume") or {}).get("h24") or 0)
            if liq < floor_tvl or vol < floor_vol:
                continue
            rec = _record_from_pair(pair, slug)
            if not rec:
                continue
            seen.add(key)
            out.append(rec)
        await asyncio.sleep(0.35)
    out.sort(
        key=lambda p: (
            0 if 8 <= float(p.get("fee_apr") or 0) <= 200 else 1,
            -min(float(p.get("fee_apr") or 0), 80.0),
            -float(p.get("vol_24h_usd") or 0),
        )
    )
    return out[:max_pools]


async def enrich_defillama_clmm(pools: list[dict[str, Any]], limit: int = 40) -> list[dict[str, Any]]:
    targets = [
        p
        for p in pools
        if p.get("source") == "defillama"
        and (p.get("category") or classify_category(p)) == CATEGORY_CLMM
        and not is_valid_pool_contract(str(p.get("chain") or ""), p.get("pool_address"))
    ][:limit]
    if not targets:
        return pools
    resolved = await asyncio.gather(*[resolve_pool(dict(p)) for p in targets], return_exceptions=True)
    by_id = {}
    for p in pools:
        key = p.get("pool_id") or f"{p.get('chain')}:{p.get('pool_address') or p.get('name')}"
        by_id[key] = p
    for orig, res in zip(targets, resolved):
        if isinstance(res, dict):
            key = orig.get("pool_id") or f"{orig.get('chain')}:{orig.get('pool_address') or orig.get('name')}"
            by_id[key] = res
    return list(by_id.values())