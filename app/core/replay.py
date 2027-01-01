"""On-demand historical LP replay via VFAT and DefiLlama prices."""

from __future__ import annotations

import asyncio
import math
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

from app.clients.http_client import get_client, safe_get_json_detail
from app.clients.vfat import chain_id_for, infer_farm_type
from app.core.validators import is_valid_evm_address
from app.core.v3_math import amount0_at_price, amount1_at_price, liquidity_from_value

_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_S = 15 * 60
_SEM = asyncio.Semaphore(2)
_TIMEOUT_S = 45.0

_LLAMA_PREFIX = {
    "eth": "ethereum",
    "ethereum": "ethereum",
    "bsc": "bsc",
    "polygon": "polygon",
    "avax": "avax",
    "arbitrum": "arbitrum",
    "optimism": "optimism",
    "base": "base",
    "hyperevm": "hyperliquid",
    "sonic": "sonic",
    "monad": "monad",
    "unichain": "unichain",
    "robinhood": "robinhood",
    "arc": "arc",
    "ink": "ink",
    "mantle": "mantle",
    "celo": "celo",
    "plasma": "plasma",
    "worldchain": "wc",
    "katana": "katana",
    "berachain": "berachain",
    "elysium": "elysium",
    "linea": "linea",
    "scroll": "scroll",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _window(days: int) -> tuple[datetime, datetime]:
    end = _now().replace(hour=0, minute=0, second=0, microsecond=0)
    start = end - timedelta(days=days)
    return start, end


def _cache_key(chain_id: int, pool: str, days: int, farm_type: str, n: int) -> str:
    start, end = _window(days)
    return f"{chain_id}:{pool.lower()}:{days}:{farm_type}:{n}:{end.date().isoformat()}"


def _num(value: Any) -> float | None:
    try:
        if value is None:
            return None
        n = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(n):
        return None
    return n


def _tick_spaces(spacing: int | None, width_pct: float = 20.0) -> int:
    sp = int(spacing or 10)
    if sp <= 0:
        sp = 10
    side = max(2.0, min(50.0, width_pct))
    n = math.ceil(-math.log(1 - side / 100.0) / math.log(1.0001) / sp)
    return max(1, min(20000, n))


def classify_replay(payload: dict[str, Any] | None, error: str | None = None) -> dict[str, Any]:
    """Mark a VFAT replay verified, unverified, or failed."""
    if error or not isinstance(payload, dict):
        return {
            "status": "failed",
            "verified": False,
            "reason": error or "empty replay",
        }
    if payload.get("status") != "done":
        return {
            "status": "failed",
            "verified": False,
            "reason": f"replay status {payload.get('status') or 'unknown'}",
        }
    strategy = payload.get("strategy") if isinstance(payload.get("strategy"), dict) else {}
    coverage = payload.get("coverage") if isinstance(payload.get("coverage"), dict) else {}
    fee_attr = coverage.get("feeAttribution") if isinstance(coverage.get("feeAttribution"), dict) else {}
    method = str(fee_attr.get("method") or "")
    reasons: list[str] = []
    if payload.get("unavailable"):
        reasons.append("replay missing components")
    if coverage.get("gaps"):
        reasons.append("coverage gaps")
    if method != "swap_steps":
        reasons.append(f"fee method {method or 'unknown'}")
    if fee_attr.get("reason"):
        reasons.append(str(fee_attr.get("reason")))
    if not fee_attr.get("verification"):
        reasons.append("fee attribution unverified")
    assumptions = payload.get("assumptions") if isinstance(payload.get("assumptions"), dict) else {}
    if assumptions.get("protocolFeeKnown") is not True:
        reasons.append("protocol fee unknown")
    needed = ("endingValueUsd", "hodlEndUsd", "feesUsd", "timeInRangePct")
    if any(_num(strategy.get(k)) is None for k in needed):
        reasons.append("incomplete PnL fields")
    ending = _num(strategy.get("endingValueUsd"))
    hodl = _num(strategy.get("hodlEndUsd"))
    fees = _num(strategy.get("feesUsd"))
    pnl = _num(strategy.get("totalPnlUsd"))
    vs = _num(strategy.get("pnlVsHodlUsd"))
    if ending is not None and pnl is not None and abs((ending - 1000.0) - pnl) > 0.05:
        reasons.append("PnL does not reconcile")
    if ending is not None and hodl is not None and vs is not None and abs((ending - hodl) - vs) > 0.05:
        reasons.append("HODL delta does not reconcile")
    verified = not reasons
    return {
        "status": "verified" if verified else "unverified",
        "verified": verified,
        "reason": "; ".join(reasons) if reasons else None,
        "fee_method": method or None,
        "ending_value_usd": ending,
        "hodl_end_usd": hodl,
        "fees_usd": fees,
        "pnl_usd": pnl,
        "pnl_vs_hodl_usd": vs,
        "time_in_range_pct": _num(strategy.get("timeInRangePct")),
        "emissions_usd": _num(strategy.get("emissionsUsd")),
        "divergence_usd": _num(strategy.get("divergenceUsd")),
    }


def principal_series(
    payload: dict[str, Any],
    prices: list[tuple[str, float, float]],
) -> list[tuple[str, float]] | None:
    """Daily LP principal marks from the replay range and DefiLlama USD prices."""
    strategy = payload.get("strategy") if isinstance(payload.get("strategy"), dict) else {}
    tokens = payload.get("tokens") if isinstance(payload.get("tokens"), dict) else {}
    t0 = tokens.get("token0") if isinstance(tokens.get("token0"), dict) else {}
    t1 = tokens.get("token1") if isinstance(tokens.get("token1"), dict) else {}
    rng = strategy.get("initialRange") if isinstance(strategy.get("initialRange"), dict) else {}
    try:
        tick_lower = int(rng.get("tickLower"))
        tick_upper = int(rng.get("tickUpper"))
        d0 = int(t0.get("decimals"))
        d1 = int(t1.get("decimals"))
    except (TypeError, ValueError):
        return None
    if tick_upper <= tick_lower or not prices:
        return None

    def tick_price(tick: int) -> float:
        return (1.0001 ** tick) * (10 ** (d0 - d1))

    p_a = tick_price(tick_lower)
    p_b = tick_price(tick_upper)
    if p_a <= 0 or p_b <= p_a:
        return None
    _, px0_0, px1_0 = prices[0]
    if px0_0 <= 0 or px1_0 <= 0:
        return None
    p0 = px0_0 / px1_0
    liquidity = liquidity_from_value(1000.0 / px1_0, p0, p_a, p_b)
    if liquidity <= 0:
        return None
    series: list[tuple[str, float]] = []
    for ts, px0, px1 in prices:
        if px0 <= 0 or px1 <= 0:
            return None
        price = px0 / px1
        x = amount0_at_price(liquidity, price, p_a, p_b)
        y = amount1_at_price(liquidity, price, p_a, p_b)
        series.append((ts, x * px0 + y * px1))
    return series or None


def max_drawdown_pct(series: list[tuple[str, float]], start_value: float = 1000.0) -> float | None:
    if not series:
        return None
    peak = start_value
    worst = 0.0
    for _, value in series:
        if value <= 0:
            return None
        peak = max(peak, value)
        worst = max(worst, (peak - value) / peak)
    return worst * 100.0


async def llama_daily_prices(
    chain: str,
    token0: str,
    token1: str,
    days: int,
    end: datetime,
) -> tuple[list[tuple[str, float, float]] | None, str | None]:
    prefix = _LLAMA_PREFIX.get(chain.lower())
    if not prefix or not is_valid_evm_address(token0) or not is_valid_evm_address(token1):
        return None, "USD history unsupported for this pool"
    keys = [f"{prefix}:{token0.lower()}", f"{prefix}:{token1.lower()}"]
    first = int(end.timestamp()) - (days - 1) * 86400
    query = urlencode({"start": first - 600, "span": days, "period": "1d", "searchWidth": "1h"})
    url = f"https://coins.llama.fi/chart/{','.join(keys)}?{query}"
    data, err = await safe_get_json_detail(url, retries=2, backoff_s=1.5, timeout_s=25.0)
    if err or not isinstance(data, dict):
        return None, err or "DefiLlama chart unavailable"
    coins = data.get("coins") if isinstance(data.get("coins"), dict) else {}
    pair = [coins.get(k) for k in keys]
    if not all(isinstance(t, dict) and (t.get("prices") or []) for t in pair):
        return None, "Incomplete USD coverage"
    points: list[tuple[str, float, float]] = []
    series0 = pair[0].get("prices") or []
    series1 = pair[1].get("prices") or []
    n = min(len(series0), len(series1), days)
    if n < max(3, days - 1):
        return None, "Daily price timestamps incomplete"
    for i in range(n):
        a, b = series0[i], series1[i]
        try:
            p0 = float(a["price"])
            p1 = float(b["price"])
            ts = datetime.fromtimestamp(int(a["timestamp"]), tz=timezone.utc).isoformat()
        except (KeyError, TypeError, ValueError):
            return None, "Daily price timestamps misaligned"
        if p0 <= 0 or p1 <= 0:
            return None, "Non-positive USD mark"
        points.append((ts, p0, p1))
    return points, None


async def _fetch_backtest(
    chain_id: int,
    pool: str,
    farm_type: str,
    days: int,
    n: int,
    *,
    retried: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
    start, end = _window(days)
    args = {
        "chainId": chain_id,
        "pool": pool,
        "farmType": farm_type,
        "depositUsd": 1000,
        "from": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "to": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "autoRebalance": "false",
        "tickSpacesBelow": n,
        "tickSpacesAbove": n,
        "rollingWindowDays": 2 if days == 7 else 7,
        "rollingStepDays": 1 if days == 7 else (3 if days == 30 else 7),
    }
    url = "https://api.vfat.io/v4/strategy-backtest?" + urlencode(args)
    from app.clients.rate_limit import cooldown_remaining, note_rate_limit

    if cooldown_remaining(url) > 0:
        return None, "HTTP 429 cooldown for VFAT backtest"
    try:
        client = await get_client()
        resp = await client.get(url, timeout=_TIMEOUT_S)
        if resp.status_code == 400:
            info = {}
            try:
                info = resp.json()
            except Exception:
                info = {}
            msg = str(info.get("error") or f"HTTP 400 for {url}")
            variants = []
            if "variants [" in msg:
                inner = msg.split("variants [", 1)[1].split("]", 1)[0]
                variants = [v.strip() for v in inner.split(",") if v.strip()]
            if variants and variants[0] != farm_type and not retried:
                return await _fetch_backtest(chain_id, pool, variants[0], days, n, retried=True)
            return None, msg
        if resp.status_code == 429:
            note_rate_limit(url, resp.headers.get("Retry-After"))
            return None, "HTTP 429 for VFAT backtest"
        if resp.status_code >= 400:
            return None, f"HTTP {resp.status_code} for {url}"
        data = resp.json()
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"
    if not isinstance(data, dict):
        return None, "invalid backtest payload"
    return data, None


def _resolve_farm_type(pool_meta: dict[str, Any] | None, explicit: str | None) -> str:
    if explicit:
        return explicit
    meta = pool_meta or {}
    if meta.get("replay_farm_type"):
        return str(meta["replay_farm_type"])
    return infer_farm_type(
        str(meta.get("vfat_protocol_id") or meta.get("dex") or ""),
        str(meta.get("deposit_kind") or "lp"),
        str(meta.get("vfat_farm_type") or ""),
    )


async def run_replay(
    *,
    chain: str,
    pool_address: str,
    days: int = 7,
    farm_type: str | None = None,
    tick_spacing: int | None = None,
    width_pct: float = 20.0,
    pool_meta: dict[str, Any] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    if days not in (7, 30, 90):
        return {"status": "failed", "verified": False, "reason": "days must be 7, 30, or 90"}
    if not is_valid_evm_address(pool_address):
        return {"status": "failed", "verified": False, "reason": "pool address required"}
    chain_id = None
    if pool_meta and pool_meta.get("chain_id"):
        try:
            chain_id = int(pool_meta["chain_id"])
        except (TypeError, ValueError):
            chain_id = None
    if chain_id is None:
        chain_id = chain_id_for(chain)
    if not chain_id:
        return {"status": "failed", "verified": False, "reason": f"unsupported chain {chain}"}
    resolved_type = _resolve_farm_type(pool_meta, farm_type)
    spacing = tick_spacing
    if spacing is None and pool_meta:
        try:
            spacing = int(pool_meta.get("tick_spacing") or 0) or None
        except (TypeError, ValueError):
            spacing = None
    n = _tick_spaces(spacing, width_pct)
    key = _cache_key(chain_id, pool_address, days, resolved_type, n)
    now_ts = _now().timestamp()
    cached = _CACHE.get(key)
    if cached and not force and cached[0] > now_ts:
        out = dict(cached[1])
        out["cached"] = True
        return out

    async with _SEM:
        cached = _CACHE.get(key)
        if cached and not force and cached[0] > _now().timestamp():
            out = dict(cached[1])
            out["cached"] = True
            return out
        payload, err = await asyncio.wait_for(
            _fetch_backtest(chain_id, pool_address, resolved_type, days, n),
            timeout=_TIMEOUT_S + 5,
        )
        classified = classify_replay(payload, err)
        start, end = _window(days)
        result: dict[str, Any] = {
            **classified,
            "chain": chain,
            "chain_id": chain_id,
            "pool_address": pool_address,
            "days": days,
            "farm_type": resolved_type,
            "tick_spaces": n,
            "deposit_usd": 1000,
            "from": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "to": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "cached": False,
            "drawdown_pct": None,
            "drawdown_note": None,
            "request_hash": (payload or {}).get("requestHash") if payload else None,
        }
        if payload:
            tokens = payload.get("tokens") if isinstance(payload.get("tokens"), dict) else {}
            t0 = ((tokens.get("token0") or {}) if isinstance(tokens.get("token0"), dict) else {}).get("address")
            t1 = ((tokens.get("token1") or {}) if isinstance(tokens.get("token1"), dict) else {}).get("address")
            if not t0 and pool_meta:
                t0 = pool_meta.get("token0_address")
            if not t1 and pool_meta:
                t1 = pool_meta.get("token1_address")
            prices, price_err = await llama_daily_prices(chain, str(t0 or ""), str(t1 or ""), days, end)
            if prices:
                series = principal_series(payload, prices)
                dd = max_drawdown_pct(series) if series else None
                result["drawdown_pct"] = None if dd is None else round(dd, 2)
                if dd is None:
                    result["drawdown_note"] = "Could not mark daily LP principal"
            else:
                result["drawdown_note"] = price_err
            result["rolling"] = payload.get("rolling")
            result["unavailable"] = payload.get("unavailable")
            coverage = payload.get("coverage") if isinstance(payload.get("coverage"), dict) else {}
            result["fee_attribution"] = coverage.get("feeAttribution")
        if result.get("status") != "failed":
            _CACHE[key] = (_now().timestamp() + _CACHE_TTL_S, dict(result))
        return result


# Back-compat alias used by older call sites.
_llama_daily_prices = llama_daily_prices


def cache_size() -> int:
    return len(_CACHE)


def clear_cache() -> None:
    _CACHE.clear()
