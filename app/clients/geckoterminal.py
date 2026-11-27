"""GeckoTerminal CLMM pool discovery with full token metadata."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from app.clients.http_client import safe_get_json_detail
from app.core.categories import CATEGORY_CLMM
from app.config import (
    GECKO_NETWORKS,
    GECKO_PRIORITY_DEXES,
    is_ve33_dex,
    is_vfat_supported_dex,
    parse_fee_tier_from_name,
)
from app.core.pool_intel import (
    dexscreener_url,
    explorer_url,
    geckoterminal_url,
    merge_pool_records,
    pool_age_days,
    wash_trade_flag,
)

_SEM = asyncio.Semaphore(2)
_DELAY = 0.35
INCLUDE = "include=base_token,quote_token,dex"

_last_scan_error: str | None = None
_last_scan_count: int = 0


def last_scan_status() -> tuple[int, str | None]:
    return _last_scan_count, _last_scan_error


def _index_included(included: list[Any] | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for item in included or []:
        if not isinstance(item, dict):
            continue
        out[item.get("id", "")] = item.get("attributes") or {}
    return out


def _token_fields(
    token_attrs: dict[str, Any] | None,
    fallback_sym: str,
) -> dict[str, Any]:
    attrs = token_attrs or {}
    sym = (attrs.get("symbol") or fallback_sym or "UNK").upper()
    addr = attrs.get("address") or ""
    price = float(attrs.get("price_usd") or attrs.get("price") or 0)
    cg = attrs.get("coingecko_coin_id") or ""
    verified = bool(str(cg).strip())
    return {
        "symbol": sym,
        "address": addr,
        "price_usd": price,
        "verified": verified if addr else False,
    }


def _parse_pair_name(name: str) -> tuple[str, str]:
    parts = re.split(r"\s*/\s*|\s+-\s+|\s+", name.upper())
    parts = [p for p in parts if p and p not in ("POOL", "V3", "CLMM")]
    if len(parts) >= 2:
        return parts[0][:24], parts[1][:24]
    return "UNK", "UNK"


def _fee_from_name_or_meta(name: str, pool_meta: str | None, major: bool) -> tuple[float, float]:
    """Return (fee_decimal, fee_tier_pct display)."""
    combined = f"{name} {pool_meta or ''}".lower()
    for label, val in [
        ("0.01%", 0.0001),
        ("0.05%", 0.0005),
        ("0.30%", 0.003),
        ("0.3%", 0.003),
        ("1.00%", 0.01),
        ("1%", 0.01),
    ]:
        if label in combined:
            return val, val * 100
    dec = parse_fee_tier_from_name(name, major)
    return dec, dec * 100


async def _fetch_dex_payload(network: str, dex_slug: str) -> dict[str, Any] | None:
    async with _SEM:
        await asyncio.sleep(_DELAY)
        url = (
            f"https://api.geckoterminal.com/api/v2/networks/{network}"
            f"/dexes/{dex_slug}/pools?{INCLUDE}&page=1"
        )
        data, err = await safe_get_json_detail(url)
        if err:
            return {"error": err, "data": [], "included": []}
        if not isinstance(data, dict):
            return {"error": "invalid JSON shape", "data": [], "included": []}
        data.setdefault("error", None)
        return data


async def _fetch_network_payload(network: str, trending: bool = False) -> dict[str, Any] | None:
    async with _SEM:
        await asyncio.sleep(_DELAY)
        if trending:
            url = (
                f"https://api.geckoterminal.com/api/v2/networks/{network}"
                f"/trending_pools?{INCLUDE}"
            )
        else:
            url = (
                f"https://api.geckoterminal.com/api/v2/networks/{network}"
                f"/pools?{INCLUDE}&sort=h24_volume_usd_desc&page=1"
            )
        data, err = await safe_get_json_detail(url)
        if err:
            return {"error": err, "data": [], "included": []}
        if not isinstance(data, dict):
            return {"error": "invalid JSON shape", "data": [], "included": []}
        data.setdefault("error", None)
        return data


def _pool_record(
    network: str,
    item: dict[str, Any],
    included_idx: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    attrs = item.get("attributes") or {}
    rel = item.get("relationships") or {}
    base_id = ((rel.get("base_token") or {}).get("data") or {}).get("id", "")
    quote_id = ((rel.get("quote_token") or {}).get("data") or {}).get("id", "")
    dex_data = (rel.get("dex") or {}).get("data") or {}
    dex_id = dex_data.get("id") or "unknown"
    name = attrs.get("name") or ""
    fb0, fb1 = _parse_pair_name(name)
    t0 = _token_fields(included_idx.get(base_id), fb0)
    t1 = _token_fields(included_idx.get(quote_id), fb1)
    pool_addr = (attrs.get("address") or "").strip()
    if not pool_addr.startswith("0x"):
        raw = item.get("id") or ""
        if isinstance(raw, str) and raw.startswith("0x"):
            pool_addr = raw.split("_")[-1] if "_" in raw else raw
    tvl = float(attrs.get("reserve_in_usd") or 0)
    vol = float(
        (attrs.get("volume_usd") or {}).get("h24")
        or attrs.get("h24_volume_usd")
        or 0
    )
    tx = attrs.get("transactions") or {}
    h24 = tx.get("h24") or {}
    buys = int(h24.get("buys") or 0)
    sells = int(h24.get("sells") or 0)
    buyers = int(h24.get("buyers") or 0)
    sellers = int(h24.get("sellers") or 0)
    tx_count = buys + sells
    major = any(x in name.upper() for x in ("ETH", "BTC", "USDC", "USDT"))
    fee_dec, fee_pct = _fee_from_name_or_meta(name, None, major)
    fee_apr = (vol * fee_dec / tvl) * 365 * 100 if tvl > 0 else 0.0
    created = attrs.get("pool_created_at") or attrs.get("created_at")
    age = pool_age_days(str(created) if created else None)
    pc = attrs.get("price_change_percentage")
    if isinstance(pc, dict):
        price_chg = float(pc.get("h24") or 0)
    else:
        price_chg = float(attrs.get("price_change_h24") or pc or 0)
    wash = wash_trade_flag(buys, sells, buyers, sellers)
    return {
        "source": "geckoterminal",
        "pool_id": f"gt:{network}:{pool_addr.lower()}",
        "chain": network,
        "dex": dex_id,
        "category": CATEGORY_CLMM,
        "name": name,
        "token0": t0["symbol"],
        "token1": t1["symbol"],
        "token0_symbol": t0["symbol"],
        "token1_symbol": t1["symbol"],
        "token0_address": t0["address"],
        "token1_address": t1["address"],
        "token0_price_usd": t0["price_usd"],
        "token1_price_usd": t1["price_usd"],
        "token0_verified": t0["verified"],
        "token1_verified": t1["verified"],
        "pool_address": pool_addr,
        "tvl_usd": tvl,
        "vol_24h_usd": vol,
        "tx_24h": tx_count,
        "buys_24h": buys,
        "sells_24h": sells,
        "buyers_24h": buyers,
        "sellers_24h": sellers,
        "wash_trade_flag": wash,
        "fee_tier": fee_dec,
        "fee_tier_pct": fee_pct,
        "fee_apr": fee_apr,
        "reward_apr": 0.0,
        "apy_base": fee_apr,
        "apy_reward": 0.0,
        "outlier": False,
        "pool_created_at": created,
        "pool_age_days": age,
        "is_new_pool": bool(age is not None and age < 7),
        "price_change_24h_pct": price_chg,
        "explorer_url": explorer_url(network, pool_addr),
        "dexscreener_url": dexscreener_url(network, pool_addr),
        "geckoterminal_url": geckoterminal_url(network, pool_addr),
        "vfat_url": "https://vfat.io/yield",
        "vfat_supported": is_vfat_supported_dex(dex_id, name=name),
        "is_ve33_dex": is_ve33_dex(dex_id, name=name),
    }


async def scan_geckoterminal(
    networks: list[str] | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    global _last_scan_error, _last_scan_count
    nets = networks or GECKO_NETWORKS
    tasks = []
    dex_queries = list(GECKO_PRIORITY_DEXES)
    for n in nets:
        tasks.append(_fetch_network_payload(n, False))
        tasks.append(_fetch_network_payload(n, True))
    for network, dex_slug in dex_queries:
        tasks.append(_fetch_dex_payload(network, dex_slug))
    results = await asyncio.gather(*tasks, return_exceptions=True)
    pools_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    errors: list[str] = []
    def _ingest_batch(network: str, batch: Any) -> None:
        if isinstance(batch, Exception):
            errors.append(str(batch))
            return
        if not isinstance(batch, dict):
            return
        if batch.get("error"):
            errors.append(str(batch["error"]))
        included_idx = _index_included(batch.get("included"))
        for item in batch.get("data") or []:
            if not isinstance(item, dict):
                continue
            rec = _pool_record(network, item, included_idx)
            if not rec or not rec.get("pool_address"):
                continue
            key = (network, rec["pool_address"].lower())
            if key in pools_by_key:
                pools_by_key[key] = merge_pool_records(pools_by_key[key], rec)
            else:
                pools_by_key[key] = rec

    idx = 0
    for n in nets:
        for _trending in (False, True):
            _ingest_batch(n, results[idx])
            idx += 1
    for network, _dex_slug in dex_queries:
        _ingest_batch(network, results[idx])
        idx += 1

    pools = list(pools_by_key.values())
    _last_scan_count = len(pools)
    _last_scan_error = "; ".join(errors) if errors else None
    return pools, _last_scan_error