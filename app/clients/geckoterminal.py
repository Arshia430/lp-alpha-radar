"""GeckoTerminal CLMM pool discovery with full token metadata."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from app.clients.http_client import safe_get_json_detail
from app.core.categories import CATEGORY_CLMM
from app.config import (
    GECKO_PRIORITY_DEXES,
    is_ve33_dex,
    is_vfat_supported_dex,
    parse_fee_tier_detailed,
)
from app.core.pool_intel import dexscreener_url, explorer_url, merge_pool_records, pool_age_days, wash_trade_flag
from app.core.validators import is_valid_evm_address, is_valid_pool_contract, is_valid_solana_address

_SEM = asyncio.Semaphore(1)
_DELAY = 2.0
_GECKO_RETRIES = 1
_MAX_GECKO_NETWORKS = 8
_NETWORK_CACHE: dict[str, list[dict[str, Any]]] = {}
_LAST_GOOD: list[dict[str, Any]] = []
INCLUDE = "include=base_token,quote_token,dex"

PINNED_NETWORKS: tuple[str, ...] = ("base", "hyperevm", "monad")

GECKO_NETWORK_PRIORITY: tuple[str, ...] = (
    "base",
    "hyperevm",
    "monad",
    "arbitrum",
    "avax",
    "eth",
    "solana",
    "optimism",
    "sonic",
    "unichain",
    "bsc",
    "berachain",
    "sui",
)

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


def _parse_gecko_identity(
    item: dict[str, Any],
    fallback_network: str,
    attrs: dict[str, Any],
) -> tuple[str, str, str | None]:
    raw_id = str(item.get("id") or "")
    gecko_network = fallback_network
    pool_addr = ""
    if "_" in raw_id:
        gecko_network, pool_addr = raw_id.split("_", 1)
    attr_addr = str(attrs.get("address") or "").strip()
    if attr_addr:
        if not pool_addr or (
            pool_addr.lower() != attr_addr.lower() and is_valid_pool_contract(gecko_network, attr_addr)
        ):
            pool_addr = attr_addr
    gecko_url: str | None = None
    if pool_addr and is_valid_pool_contract(gecko_network, pool_addr):
        gecko_url = f"https://www.geckoterminal.com/{gecko_network}/pools/{pool_addr}"
    return gecko_network, pool_addr, gecko_url


def _fee_from_name_or_meta(name: str, pool_meta: str | None, major: bool) -> tuple[float, float, bool]:
    dec, estimated = parse_fee_tier_detailed(f"{name} {pool_meta or ''}")
    return dec, dec * 100, estimated


async def _fetch_dex_payload(network: str, dex_slug: str) -> dict[str, Any] | None:
    async with _SEM:
        await asyncio.sleep(_DELAY)
        url = (
            f"https://api.geckoterminal.com/api/v2/networks/{network}"
            f"/dexes/{dex_slug}/pools?{INCLUDE}&page=1"
        )
        data, err = await safe_get_json_detail(url, retries=_GECKO_RETRIES, backoff_s=2.0)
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
        data, err = await safe_get_json_detail(url, retries=_GECKO_RETRIES, backoff_s=2.0)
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
    gecko_network, pool_addr, gecko_url = _parse_gecko_identity(item, network, attrs)
    if not is_valid_pool_contract(gecko_network, pool_addr):
        return None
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
    fee_dec, fee_pct, fee_estimated = _fee_from_name_or_meta(name, None, major)
    raw_fee = attrs.get("pool_fee") or attrs.get("fee_tier") or attrs.get("fee")
    if raw_fee not in (None, ""):
        try:
            fv = float(raw_fee)
            if fv >= 100:
                fee_dec = fv / 1_000_000.0
            elif fv > 1:
                fee_dec = fv / 10_000.0
            elif fv > 0.05:
                fee_dec = fv / 100.0
            else:
                fee_dec = fv
            fee_pct = fee_dec * 100
            fee_estimated = False
        except (TypeError, ValueError):
            pass
    if fee_estimated:
        fee_apr = 0.0
    else:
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
        "pool_id": f"gt:{gecko_network}:{pool_addr.lower() if pool_addr.startswith('0x') else pool_addr}",
        "chain": gecko_network,
        "gecko_network": gecko_network,
        "dex": dex_id,
        "dex_id": dex_id,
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
        "fee_estimated": fee_estimated,
        "fee_apr": fee_apr,
        "reward_apr": 0.0,
        "apy_base": fee_apr,
        "apy_reward": 0.0,
        "outlier": False,
        "pool_created_at": created,
        "pool_age_days": age,
        "is_new_pool": bool(age is not None and age < 7),
        "price_change_24h_pct": price_chg,
        "explorer_url": explorer_url(gecko_network, pool_addr) if is_valid_evm_address(pool_addr) else None,
        "dexscreener_url": dexscreener_url(gecko_network, pool_addr) if is_valid_evm_address(pool_addr) else (
            dexscreener_url(gecko_network, pool_addr) if is_valid_solana_address(pool_addr) else None
        ),
        "geckoterminal_url": gecko_url,
        "geckoterminal_verified": bool(gecko_url),
        "vfat_url": (
            f"https://vfat.io/yield?search={pool_addr}"
            if is_vfat_supported_dex(dex_id, name=name)
            else None
        ),
        "vfat_supported": is_vfat_supported_dex(dex_id, name=name),
        "is_ve33_dex": is_ve33_dex(dex_id, name=name),
    }


async def fetch_live_network_ids() -> list[str]:
    url = "https://api.geckoterminal.com/api/v2/networks?page=1"
    async with _SEM:
        await asyncio.sleep(_DELAY)
        data, err = await safe_get_json_detail(url, retries=_GECKO_RETRIES, backoff_s=2.0)
    if err or not isinstance(data, dict):
        return list(GECKO_NETWORK_PRIORITY)
    return [
        str((row.get("id") or "")).strip()
        for row in (data.get("data") or [])
        if isinstance(row, dict) and row.get("id")
    ]


async def pick_scan_networks(max_n: int = _MAX_GECKO_NETWORKS) -> list[str]:
    """Always try Base, HyperEVM, and Monad, then fill with live major networks."""
    live = set(await fetch_live_network_ids())
    picked: list[str] = [n for n in PINNED_NETWORKS]
    for net in GECKO_NETWORK_PRIORITY:
        if net in picked:
            continue
        if live and net not in live:
            continue
        picked.append(net)
        if len(picked) >= max_n:
            break
    return picked[:max_n]


async def scan_geckoterminal(
    networks: list[str] | None = None,
    *,
    max_networks: int = _MAX_GECKO_NETWORKS,
    volume_only: bool = True,
    skip_network_discovery: bool = False,
) -> tuple[list[dict[str, Any]], str | None]:
    global _last_scan_error, _last_scan_count
    if networks is None:
        # Skip the extra /networks discovery call; it spends quota before pool reads.
        nets = list(GECKO_NETWORK_PRIORITY)[:max_networks]
    else:
        nets = list(networks)[:max_networks]
    _ = skip_network_discovery
    if not nets:
        nets = list(GECKO_NETWORK_PRIORITY)[:max_networks]
    results: list[Any] = []
    rate_limited = False
    for n in nets:
        payload = await _fetch_network_payload(n, False)
        if isinstance(payload, dict) and "429" in str(payload.get("error") or ""):
            rate_limited = True
            cached = _NETWORK_CACHE.get(n) or []
            if cached:
                payload = {"data": [], "included": [], "error": payload.get("error"), "stale_rows": cached}
        results.append(payload)
        if not volume_only and not rate_limited:
            results.append(await _fetch_network_payload(n, True))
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
        for stale in batch.get("stale_rows") or []:
            item = dict(stale)
            item["stale"] = True
            item["stale_source"] = "geckoterminal"
            gnet = item.get("gecko_network") or network
            addr = str(item.get("pool_address") or "")
            addr_key = addr.lower() if addr.startswith("0x") else addr
            key = (gnet, addr_key)
            if key not in pools_by_key:
                pools_by_key[key] = item
        included_idx = _index_included(batch.get("included"))
        for item in batch.get("data") or []:
            if not isinstance(item, dict):
                continue
            rec = _pool_record(network, item, included_idx)
            if not rec or not rec.get("pool_address"):
                continue
            gnet = rec.get("gecko_network") or network
            addr_key = rec["pool_address"].lower() if str(rec["pool_address"]).startswith("0x") else rec["pool_address"]
            key = (gnet, addr_key)
            if key in pools_by_key:
                pools_by_key[key] = merge_pool_records(pools_by_key[key], rec)
            else:
                pools_by_key[key] = rec

    for idx, n in enumerate(nets):
        _ingest_batch(n, results[idx])
    if not rate_limited:
        for network, dex_slug in GECKO_PRIORITY_DEXES:
            if network not in nets:
                continue
            batch = await _fetch_dex_payload(network, dex_slug)
            if isinstance(batch, dict) and batch.get("error") and "404" in str(batch.get("error")):
                continue
            if isinstance(batch, dict) and "429" in str(batch.get("error") or ""):
                errors.append(str(batch.get("error")))
                break
            _ingest_batch(network, batch)

    pools = list(pools_by_key.values())
    global _LAST_GOOD
    if pools:
        _LAST_GOOD = [dict(p) for p in pools]
        by_net: dict[str, list[dict[str, Any]]] = {}
        for row in pools:
            by_net.setdefault(str(row.get("gecko_network") or row.get("chain") or ""), []).append(dict(row))
        _NETWORK_CACHE.update(by_net)
    elif _LAST_GOOD:
        pools = []
        for row in _LAST_GOOD:
            item = dict(row)
            item["stale"] = True
            item["stale_source"] = "geckoterminal"
            pools.append(item)
        errors.append("using stale GeckoTerminal snapshot")
    _last_scan_count = len(pools)
    if errors and pools:
        _last_scan_error = "partial: " + "; ".join(errors[:6])
    elif errors:
        _last_scan_error = "; ".join(errors)
    else:
        _last_scan_error = None if pools else "no gecko pools"
    return pools, _last_scan_error