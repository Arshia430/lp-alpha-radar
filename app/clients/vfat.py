"""vfat.io farm scanner.

Public data lives at https://api.vfat.io/v4/farms?chainId=<id>.
APR and TVL are on ``snapshot`` (lpApr, stakingApr, poolLiquidity).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from app.clients.http_client import get_client
from app.core.categories import CATEGORY_CLMM
from app.core.validators import is_valid_pool_contract

# Base, HyperEVM, Avalanche, Arbitrum. Payloads are multi-megabyte, so each chain is read for a bounded time.
VFAT_CHAIN_IDS: tuple[int, ...] = (999, 43114, 8453, 42161)
_READ_BUDGET_S = 40.0

_CHAIN_IDS = {
    "1": "eth",
    "10": "optimism",
    "56": "bsc",
    "137": "polygon",
    "143": "monad",
    "146": "sonic",
    "999": "hyperevm",
    "8453": "base",
    "42161": "arbitrum",
    "43114": "avax",
    "10143": "monad",
}

_SEM = asyncio.Semaphore(1)
_MIN_TVL = 50_000.0

_last_scan_error: str | None = None
_last_scan_count: int = 0


def last_scan_status() -> tuple[int, str | None]:
    return _last_scan_count, _last_scan_error


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _salvage_json_array(raw: str) -> list[dict[str, Any]]:
    """Parse a JSON array even when the download stopped mid-object."""
    text = raw.lstrip()
    if not text.startswith("["):
        return []
    if text.rstrip().endswith("]"):
        try:
            data = json.loads(text)
            return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
        except json.JSONDecodeError:
            pass
    depth = 0
    in_str = False
    esc = False
    last = None
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 1 and ch == "}":
                last = i
    if last is None:
        return []
    try:
        data = json.loads(text[: last + 1] + "]")
    except json.JSONDecodeError:
        return []
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def _chain_slug(chain_id: Any) -> str:
    s = str(chain_id or "").lower()
    if s in _CHAIN_IDS:
        return _CHAIN_IDS[s]
    if s in ("avalanche", "avax"):
        return "avax"
    if "hyper" in s:
        return "hyperevm"
    if s in ("ethereum", "mainnet"):
        return "eth"
    return s.replace(" ", "") or "unknown"


def _symbols(pool: dict[str, Any]) -> tuple[str, str, str]:
    underlying = pool.get("underlying") or []
    syms = [
        str(item.get("symbol") or "").upper()
        for item in underlying
        if isinstance(item, dict) and item.get("symbol")
    ]
    if len(syms) >= 2:
        return syms[0], syms[1], f"{syms[0]}/{syms[1]}"
    label = str(pool.get("symbol") or pool.get("name") or "")
    parts = label.replace("-", "/").split("/")
    t0 = (parts[0] if parts else "UNK").upper()
    t1 = (parts[1] if len(parts) > 1 else "UNK").upper()
    return t0, t1, label or f"{t0}/{t1}"


def _pool_address(chain: str, pool: dict[str, Any], farm_addr: str) -> str | None:
    for raw in (pool.get("address"), pool.get("poolId"), farm_addr):
        if is_valid_pool_contract(chain, raw):
            return str(raw)
    return None


def _farm_record(farm: dict[str, Any]) -> dict[str, Any] | None:
    if farm.get("isKilled"):
        return None
    proto = farm.get("protocol") if isinstance(farm.get("protocol"), dict) else {}
    pool = farm.get("pool") if isinstance(farm.get("pool"), dict) else {}
    underlying = pool.get("underlying") or []
    if isinstance(underlying, list) and underlying and sum(isinstance(item, dict) for item in underlying) < 2:
        return None
    snap = farm.get("snapshot") if isinstance(farm.get("snapshot"), dict) else {}
    dex = str(proto.get("name") or farm.get("protocol") or farm.get("dex") or farm.get("project") or "vfat")
    if isinstance(dex, dict):
        dex = str(dex.get("name") or "vfat")
    chain = _chain_slug(farm.get("chainId") or farm.get("chain") or farm.get("chain_id"))
    t0, t1, pair = _symbols(pool if pool else farm)
    if not pair or pair in ("UNK/UNK", "/"):
        pair = str(farm.get("pair") or farm.get("symbol") or farm.get("name") or "")
    if not pair:
        return None
    lp_apr = _num(snap.get("lpApr") if snap else farm.get("apyBase") or farm.get("feeApr") or farm.get("feeApy"))
    reward_apr = _num(snap.get("stakingApr") if snap else 0) + _num(snap.get("offChainRewardsApr") if snap else 0)
    if reward_apr <= 0:
        reward_apr = _num(farm.get("apyReward") or farm.get("rewardApr") or farm.get("rewardsApr"))
    total = _num(snap.get("apr") if snap else farm.get("apr"))
    if reward_apr <= 0 and total > lp_apr:
        reward_apr = total - lp_apr
    if lp_apr + reward_apr <= 0:
        return None
    tvl = _num(
        (snap.get("poolLiquidity") if snap else None)
        or (snap.get("inRangeLiquidity") if snap else None)
        or farm.get("tvlUsd")
        or farm.get("tvl")
    )
    if tvl < _MIN_TVL:
        return None
    farm_addr = str(farm.get("address") or "")
    addr = _pool_address(chain, pool, farm_addr)
    search = pair.replace(" ", "%20")
    proto_url = str(proto.get("url") or "")
    vfat_url = proto_url if proto_url.startswith("http") else f"https://vfat.io/yield?search={search}"
    fee_raw = pool.get("fee")
    fee_dec = None
    if fee_raw not in (None, ""):
        fv = _num(fee_raw)
        if fv >= 100:
            fee_dec = fv / 1_000_000.0
        elif fv > 1:
            fee_dec = fv / 10_000.0
        elif fv > 0:
            fee_dec = fv
    return {
        "source": "vfat",
        "category": CATEGORY_CLMM,
        "pool_id": f"vfat:{chain}:{farm_addr or pair}",
        "chain": chain,
        "dex": dex,
        "dex_id": dex,
        "name": pair,
        "token0": t0,
        "token1": t1,
        "token0_symbol": t0,
        "token1_symbol": t1,
        "token0_address": "",
        "token1_address": "",
        "pool_address": addr,
        "tvl_usd": tvl,
        "vol_24h_usd": 0.0,
        "fee_tier": fee_dec,
        "fee_apr": round(lp_apr, 4),
        "reward_apr": round(reward_apr, 4),
        "apy_base": round(lp_apr, 4),
        "apy_reward": round(reward_apr, 4),
        "effective_apr": round(lp_apr + reward_apr, 4),
        "fee_source": "vfat",
        "fee_estimated": False,
        "vfat_supported": True,
        "vfat_url": vfat_url,
        "outlier": False,
        "wash_trade_flag": False,
        "is_ve33_dex": False,
    }


async def _fetch_chain(chain_id: int) -> tuple[list[dict[str, Any]], str | None]:
    url = f"https://api.vfat.io/v4/farms?chainId={chain_id}"
    chunks: list[bytes] = []
    async with _SEM:
        try:
            client = await get_client()
            async with client.stream("GET", url, timeout=httpx.Timeout(55.0, connect=10.0)) as resp:
                if resp.status_code >= 400:
                    return [], f"HTTP {resp.status_code} for {url}"
                loop = asyncio.get_running_loop()
                deadline = loop.time() + _READ_BUDGET_S
                async for chunk in resp.aiter_bytes():
                    if chunk:
                        chunks.append(chunk)
                    if loop.time() >= deadline:
                        break
        except Exception as exc:
            if not chunks:
                return [], f"{type(exc).__name__}: {exc} ({url})"
    farms = _salvage_json_array(b"".join(chunks).decode("utf-8", "replace"))
    if farms:
        return farms, None
    return [], f"no farms parsed for chain {chain_id}"


async def scan_vfat() -> tuple[list[dict[str, Any]], str | None]:
    global _last_scan_error, _last_scan_count
    batches = await asyncio.gather(*[_fetch_chain(cid) for cid in VFAT_CHAIN_IDS])
    farms: list[dict[str, Any]] = []
    errors: list[str] = []
    for batch, err in batches:
        if err:
            errors.append(err)
        farms.extend(batch)
    pools = [rec for farm in farms if (rec := _farm_record(farm))]
    pools.sort(key=lambda p: -(float(p.get("effective_apr") or 0)))
    if len(pools) > 500:
        pools = pools[:500]
    _last_scan_count = len(pools)
    if pools:
        _last_scan_error = None
        return pools, None
    _last_scan_error = errors[0] if errors else "vfat API unavailable"
    return [], _last_scan_error
