"""DefiLlama yields scanner with underlying token addresses."""

from __future__ import annotations

import re
from typing import Any

from app.clients.http_client import safe_get_json_detail
from app.config import (
    DEFILLAMA_CHAIN_NAMES,
    is_ve33_dex,
    is_vfat_supported_dex,
    parse_fee_tier_from_name,
)
from app.core.categories import classify_category, protocol_matches_v3
from app.core.pool_intel import explorer_url

YIELDS_URL = "https://yields.llama.fi/pools"

_last_scan_error: str | None = None
_last_scan_count: int = 0


def last_scan_status() -> tuple[int, str | None]:
    return _last_scan_count, _last_scan_error


def _chain_slug(chain: str) -> str:
    c = chain.lower().replace(" ", "")
    mapping = {
        "hyperliquid": "hyperevm",
        "avalanche": "avax",
        "ethereum": "eth",
        "binance": "bsc",
    }
    return mapping.get(c, c)


def _fee_from_meta(pool_meta: str | None, symbol: str) -> tuple[float, float]:
    major = any(x in symbol.upper() for x in ("ETH", "BTC", "USDC"))
    return _parse_meta(pool_meta, symbol, major)


def _parse_meta(pool_meta: str | None, symbol: str, major: bool) -> tuple[float, float]:
    text = f"{pool_meta or ''} {symbol}"
    for label, val in [
        ("0.01%", 0.0001),
        ("0.05%", 0.0005),
        ("0.30%", 0.003),
        ("0.3%", 0.003),
        ("1.00%", 0.01),
        ("1%", 0.01),
    ]:
        if label in text:
            return val, val * 100
    dec = parse_fee_tier_from_name(symbol, major)
    return dec, dec * 100


async def scan_defillama() -> tuple[list[dict[str, Any]], str | None]:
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
        if chain not in DEFILLAMA_CHAIN_NAMES:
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
        pool_id = str(p.get("pool") or f"ll:{chain}:{project}:{symbol}")
        meta = p.get("poolMeta") or ""
        underlying = p.get("underlyingTokens") or []
        if not isinstance(underlying, list):
            underlying = []
        parts = re.split(r"[-/]", symbol.replace(" ", ""))
        t0 = parts[0].upper() if parts else "UNK"
        t1 = parts[1].upper() if len(parts) > 1 else "UNK"
        chain_slug = _chain_slug(chain)
        fee_dec, fee_pct = _fee_from_meta(meta if isinstance(meta, str) else str(meta), symbol)
        addr0 = underlying[0] if len(underlying) > 0 else ""
        addr1 = underlying[1] if len(underlying) > 1 else ""
        pool_addr = pool_id if pool_id.startswith("0x") else ""
        if re.match(r"^0x[a-fA-F0-9]{40}$", pool_id):
            pool_addr = pool_id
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
                "pool_address": pool_addr or pool_id,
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
                "fee_apr": apy_base,
                "reward_apr": apy_reward,
                "apy_base": apy_base,
                "apy_reward": apy_reward,
                "total_apy": apy,
                "outlier": bool(p.get("outlier")),
                "explorer_url": explorer_url(chain_slug, pool_addr) if pool_addr.startswith("0x") else None,
                "effective_apr": apy_base + apy_reward,
                "is_ve33_dex": is_ve33_dex(project, project, symbol),
                "vfat_supported": is_vfat_supported_dex(project, project, symbol),
                "vfat_url": f"https://vfat.io/yield?search={symbol.replace(' ', '%20')}",
            }
        )
    _last_scan_count = len(pools)
    _last_scan_error = None
    return pools, None