"""vfat.io farm scanner with API fallback."""

from __future__ import annotations

from typing import Any

from app.clients.http_client import safe_get_json_detail
from app.config import is_vfat_supported_dex
from app.core.categories import CATEGORY_CLMM

VFAT_ENDPOINTS = (
    "https://api.vfat.io/v3/chains/base/farms",
    "https://api.vfat.io/v3/chains/arbitrum/farms",
    "https://api.vfat.io/v3/chains/optimism/farms",
    "https://api.vfat.io/v3/chains/avalanche/farms",
    "https://api.vfat.io/v1/farms",
    "https://api.vfat.io/v2/farms",
    "https://api.vfat.io/v3/farms",
    "https://vfat.io/api/farms",
)

_CHAIN_IDS = {
    "1": "eth",
    "10": "optimism",
    "56": "bsc",
    "137": "polygon",
    "8453": "base",
    "42161": "arbitrum",
    "43114": "avax",
    "146": "sonic",
}

_last_scan_error: str | None = None
_last_scan_count: int = 0


def last_scan_status() -> tuple[int, str | None]:
    return _last_scan_count, _last_scan_error


def _flatten_farms(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in ("farms", "data", "items", "pools"):
            inner = payload.get(key)
            if isinstance(inner, list):
                return [x for x in inner if isinstance(x, dict)]
    return []


def _chain_from_farm(farm: dict[str, Any]) -> str:
    for k in ("chain", "network", "chainId", "chain_id"):
        v = farm.get(k)
        if v is None or v == "":
            continue
        s = str(v).lower()
        if s in _CHAIN_IDS:
            return _CHAIN_IDS[s]
        if s in ("avalanche", "avax"):
            return "avax"
        if "hyper" in s:
            return "hyperevm"
        if s in ("ethereum", "mainnet"):
            return "eth"
        return s.replace(" ", "")
    return "base"


def _farm_record(farm: dict[str, Any]) -> dict[str, Any] | None:
    dex = str(
        farm.get("protocol")
        or farm.get("dex")
        or farm.get("project")
        or farm.get("platform")
        or "vfat"
    )
    pair = str(
        farm.get("pair")
        or farm.get("symbol")
        or farm.get("name")
        or farm.get("poolName")
        or ""
    )
    if not pair:
        return None
    chain = _chain_from_farm(farm)
    parts = pair.replace("-", "/").split("/")
    t0 = (parts[0] if parts else "UNK").upper()
    t1 = (parts[1] if len(parts) > 1 else "UNK").upper()
    addr = str(farm.get("address") or farm.get("poolAddress") or farm.get("pool") or "")
    apy_base = float(farm.get("apyBase") or farm.get("feeApy") or farm.get("baseApr") or farm.get("feeApr") or 0)
    apy_reward = float(
        farm.get("apyReward") or farm.get("rewardApy") or farm.get("rewardsApr") or farm.get("emissionApr") or 0
    )
    if apy_reward == 0 and farm.get("apr") not in (None, ""):
        total = float(farm.get("apr") or 0)
        apy_reward = max(0.0, total - apy_base)
    tvl = float(farm.get("tvlUsd") or farm.get("tvl") or farm.get("liquidity") or 0)
    vfat_ok = is_vfat_supported_dex(dex, name=pair)
    farm_id = str(farm.get("id") or addr or f"{chain}:{dex}:{pair}")
    vfat_url = f"https://vfat.io/yield?search={pair.replace(' ', '%20')}"
    return {
        "source": "vfat",
        "category": CATEGORY_CLMM,
        "pool_id": f"vfat:{farm_id}",
        "chain": chain,
        "dex": dex,
        "name": pair,
        "token0": t0,
        "token1": t1,
        "token0_symbol": t0,
        "token1_symbol": t1,
        "token0_address": str(farm.get("token0") or farm.get("token0Address") or ""),
        "token1_address": str(farm.get("token1") or farm.get("token1Address") or ""),
        "pool_address": addr if str(addr).startswith("0x") and len(str(addr)) == 42 else None,
        "tvl_usd": tvl,
        "vol_24h_usd": float(farm.get("volumeUsd24h") or farm.get("volume24h") or 0),
        "fee_apr": apy_base,
        "reward_apr": apy_reward,
        "apy_base": apy_base,
        "apy_reward": apy_reward,
        "effective_apr": apy_base + apy_reward,
        "fee_source": "vfat",
        "fee_estimated": False,
        "vfat_supported": True,
        "vfat_url": vfat_url,
        "outlier": False,
        "wash_trade_flag": False,
    }


async def scan_vfat() -> tuple[list[dict[str, Any]], str | None]:
    global _last_scan_error, _last_scan_count
    farms: list[dict[str, Any]] = []
    errors: list[str] = []
    for url in VFAT_ENDPOINTS:
        raw, err = await safe_get_json_detail(url, retries=1)
        if err:
            errors.append(err)
            continue
        batch = _flatten_farms(raw)
        if batch:
            farms.extend(batch)
    if not farms:
        _last_scan_count = 0
        _last_scan_error = errors[-1] if errors else "vfat API unavailable"
        return [], _last_scan_error
    pools: list[dict[str, Any]] = []
    for farm in farms:
        rec = _farm_record(farm)
        if rec:
            pools.append(rec)
    _last_scan_count = len(pools)
    _last_scan_error = None
    return pools, None