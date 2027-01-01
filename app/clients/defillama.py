"""DefiLlama yields scanner with underlying token addresses."""

from __future__ import annotations

import re
from typing import Any

from app.clients.http_client import safe_get_json_detail
from app.config import (
    TVL_MIN_LENDING_USD,
    TVL_TRAP_MIN,
    is_ve33_dex,
    is_vfat_supported_dex,
    parse_fee_tier_detailed,
)
from app.core.categories import CATEGORY_CLMM, CATEGORY_LENDING, CATEGORY_YIELD, classify_category, protocol_matches_v3
from app.core.pool_intel import explorer_url
from app.core.validators import is_valid_pool_contract, sanitize_pool_address

YIELDS_URL = "https://yields.llama.fi/pools"

_last_scan_error: str | None = None
_last_scan_count: int = 0


def last_scan_status() -> tuple[int, str | None]:
    return _last_scan_count, _last_scan_error


def _chain_slug(chain: str) -> str:
    c = chain.lower().replace(" ", "")
    mapping = {
        "hyperliquid": "hyperevm",
        "hyperevm": "hyperevm",
        "hyperliquidl1": "hyperevm",
        "opmainnet": "optimism",
        "robinhoodchain": "robinhood",
        "avalanche": "avax",
        "ethereum": "eth",
        "binance": "bsc",
        "monad": "monad",
        "sui": "sui",
    }
    return mapping.get(c, c)


def _passes_llama_gates(category: str, tvl: float, apy: float) -> bool:
    if tvl <= 0:
        return False
    if category == CATEGORY_CLMM and tvl < TVL_TRAP_MIN:
        return False
    if category in (CATEGORY_YIELD, CATEGORY_LENDING) and tvl < TVL_MIN_LENDING_USD:
        return False
    if apy > 2000:
        return False
    return True


def _fee_from_meta(pool_meta: str | None, symbol: str) -> tuple[float, float, bool]:
    major = any(x in symbol.upper() for x in ("ETH", "BTC", "USDC"))
    return _parse_meta(pool_meta, symbol, major)


def _parse_meta(pool_meta: str | None, symbol: str, major: bool) -> tuple[float, float, bool]:
    dec, estimated = parse_fee_tier_detailed(f"{pool_meta or ''} {symbol}")
    return dec, dec * 100, estimated


async def scan_defillama(
    *,
    fast: bool = False,
    max_pools: int | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    global _last_scan_error, _last_scan_count
    data, err = await safe_get_json_detail(YIELDS_URL)
    if err or not data or not isinstance(data, dict):
        _last_scan_count = 0
        _last_scan_error = err or "empty response"
        return [], _last_scan_error
    raw = data.get("data") or []
    pools: list[dict[str, Any]] = []
    for p in raw:
        chain = p.get("chain") or ""
        if not chain:
            continue
        tvl_early = float(p.get("tvlUsd") or 0)
        if fast and tvl_early < TVL_TRAP_MIN:
            continue
        if not fast and tvl_early < 1000:
            continue
        project = p.get("project") or ""
        stub = {"dex": project, "name": p.get("symbol") or project, "source": "defillama"}
        if not protocol_matches_v3(stub):
            continue
        category = classify_category(stub)
        symbol = p.get("symbol") or project
        tvl = float(p.get("tvlUsd") or 0)
        apy_base = float(p.get("apyBase") or 0)
        apy_reward = float(p.get("apyReward") or 0)
        apy = float(p.get("apy") or apy_base + apy_reward)
        if not _passes_llama_gates(category, tvl, apy):
            continue
        pool_id = str(p.get("pool") or f"ll:{chain}:{project}:{symbol}")
        defillama_pool_id = pool_id
        meta = p.get("poolMeta") or ""
        underlying = p.get("underlyingTokens") or []
        if not isinstance(underlying, list):
            underlying = []
        parts = re.split(r"[-/]", symbol.replace(" ", ""))
        t0 = parts[0].upper() if parts else "UNK"
        t1 = parts[1].upper() if len(parts) > 1 else "UNK"
        chain_slug = _chain_slug(chain)
        fee_dec, fee_pct, fee_estimated = _fee_from_meta(meta if isinstance(meta, str) else str(meta), symbol)
        addr0 = underlying[0] if len(underlying) > 0 else ""
        addr1 = underlying[1] if len(underlying) > 1 else ""
        pool_addr = sanitize_pool_address(chain_slug, pool_id if pool_id.startswith("0x") else "")
        pools.append(
            {
                "source": "defillama",
                "pool_id": f"ll:{pool_id}",
                "chain": chain_slug,
                "dex": project,
                "category": category,
                "name": symbol,
                "token0": t0,
                "token1": t1,
                "token0_symbol": t0,
                "token1_symbol": t1,
                "token0_address": addr0,
                "token1_address": addr1,
                "token0_verified": bool(addr0),
                "token1_verified": bool(addr1),
                "token0_price_usd": 0.0,
                "token1_price_usd": 0.0,
                "pool_address": pool_addr,
                "defillama_pool_id": defillama_pool_id,
                "geckoterminal_url": None,
                "geckoterminal_verified": False,
                "dexscreener_url": None,
                "underlying_tokens": underlying,
                "pool_meta": meta,
                "tvl_usd": tvl,
                "vol_24h_usd": 0.0,
                "tx_24h": None,
                "buys_24h": 0,
                "sells_24h": 0,
                "buyers_24h": 0,
                "sellers_24h": 0,
                "wash_trade_flag": False,
                "fee_tier": fee_dec,
                "fee_tier_pct": fee_pct,
                "fee_estimated": fee_estimated,
                "fee_apr": apy_base,
                "reward_apr": apy_reward,
                "apy_base": apy_base,
                "apy_reward": apy_reward,
                "fee_source": "defillama",
                "fee_estimated": False,
                "total_apy": apy,
                "outlier": bool(p.get("outlier")),
                "explorer_url": explorer_url(chain_slug, pool_addr) if pool_addr else None,
                "effective_apr": apy_base + apy_reward,
                "is_ve33_dex": is_ve33_dex(project, project, symbol),
                "vfat_supported": is_vfat_supported_dex(project, project, symbol),
                "vfat_url": (
                    f"https://vfat.io/yield?search={symbol.replace(' ', '%20')}"
                    if is_vfat_supported_dex(project, project, symbol)
                    else None
                ),
            }
        )
    cap = max_pools if max_pools is not None else (200 if fast else 800)
    del data, raw
    if len(pools) > cap:
        pools = sorted(pools, key=lambda x: -float(x.get("tvl_usd") or 0))[:cap]
    _last_scan_count = len(pools)
    _last_scan_error = None
    return pools, None