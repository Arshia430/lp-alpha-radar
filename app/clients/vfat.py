"""vfat.io farm scanner.

Primary source: a few paged ``/v4/yield-opportunities`` queries without a
chain filter, which cover every network VFAT tracks. When they fail, each main
chain is fetched on its own, and ``/v4/farms`` is the last resort.

Direct LP fees and staked gauge rewards are stored as separate routes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

import httpx

from app.clients.http_client import get_client, safe_get_json_detail
from app.config import is_ve33_dex
from app.core.categories import CATEGORY_CLMM
from app.core.price_band import convert_vfat_band
from app.core.validators import is_valid_pool_contract
from app.core.yield_routes import apply_route_yield

logger = logging.getLogger("lp_alpha.vfat")
_V4_POOL_ID = re.compile(r"poolId=(0x[0-9a-fA-F]{64})\b")

# Base, HyperEVM, Avalanche, Arbitrum, Ethereum, BNB.
VFAT_CHAIN_IDS: tuple[int, ...] = (8453, 999, 43114, 42161, 1, 56)
_MIN_TVL = 50_000.0
_MIN_TVL_API = 50  # VFAT minTVL is thousands of USD.
_PAGE_SIZE = 50
_PAGES_BY_APR = 2
_PAGES_BY_TVL = 1
_PER_CHAIN_CAP = 120
_CHAIN_CONCURRENCY = 2
_CHAIN_CACHE: dict[int, tuple[float, list[dict[str, Any]]]] = {}
_WAIT_BUDGET_S = 90.0
_CHAIN_CACHE_TTL_S = 20 * 60
_READ_BUDGET_S = 40.0
_MAX_ROUTE_APR = 5000.0

_CHAIN_IDS = {
    "1": "eth",
    "10": "optimism",
    "56": "bsc",
    "137": "polygon",
    "143": "monad",
    "146": "sonic",
    "999": "hyperevm",
    "130": "unichain",
    "480": "worldchain",
    "3338": "peaq",
    "4217": "tempo",
    "4663": "robinhood",
    "5000": "mantle",
    "5042": "arc",
    "9745": "plasma",
    "42220": "celo",
    "57073": "ink",
    "59144": "linea",
    "80094": "berachain",
    "99901": "elysium",
    "369": "pulsechain",
    "677": "botchain",
    "4326": "megaeth",
    "42793": "etherlink",
    "43111": "hemi",
    "534352": "scroll",
    "747474": "katana",
    "8453": "base",
    "42161": "arbitrum",
    "43114": "avax",
    "10143": "monad",
}

CHAIN_SLUG_TO_ID = {
    "eth": 1,
    "ethereum": 1,
    "optimism": 10,
    "bsc": 56,
    "bnb": 56,
    "polygon": 137,
    "sonic": 146,
    "hyperevm": 999,
    "base": 8453,
    "arbitrum": 42161,
    "avax": 43114,
    "avalanche": 43114,
    "monad": 143,
    "unichain": 130,
    "worldchain": 480,
    "robinhood": 4663,
    "mantle": 5000,
    "arc": 5042,
    "plasma": 9745,
    "celo": 42220,
    "ink": 57073,
    "linea": 59144,
    "berachain": 80094,
    "elysium": 99901,
    "scroll": 534352,
    "katana": 747474,
}

_last_scan_error: str | None = None
_last_scan_count: int = 0
_last_scan_detail: dict[str, Any] = {}


def last_scan_status() -> tuple[int, str | None]:
    return _last_scan_count, _last_scan_error


def last_scan_detail() -> dict[str, Any]:
    return dict(_last_scan_detail)


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


class _FarmPump:
    """Pull one farm object at a time out of a JSON array stream."""

    def __init__(self) -> None:
        self.depth = 0
        self.in_str = False
        self.esc = False
        self.capturing = False
        self.seen_array = False
        self.parts: list[str] = []

    def feed(self, text: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for ch in text:
            if self.in_str:
                if self.capturing:
                    self.parts.append(ch)
                if self.esc:
                    self.esc = False
                elif ch == "\\":
                    self.esc = True
                elif ch == '"':
                    self.in_str = False
                continue
            if ch == '"':
                self.in_str = True
                if self.capturing:
                    self.parts.append(ch)
                continue
            if not self.seen_array:
                if ch == "[":
                    self.seen_array = True
                continue
            if ch == "{":
                if self.depth == 0:
                    self.capturing = True
                    self.parts = ["{"]
                elif self.capturing:
                    self.parts.append(ch)
                self.depth += 1
                continue
            if ch == "}":
                if self.capturing:
                    self.parts.append(ch)
                self.depth = max(0, self.depth - 1)
                if self.depth == 0 and self.capturing:
                    raw = "".join(self.parts)
                    self.parts = []
                    self.capturing = False
                    try:
                        obj = json.loads(raw)
                    except json.JSONDecodeError:
                        obj = None
                    if isinstance(obj, dict):
                        found.append(obj)
                continue
            if self.capturing:
                self.parts.append(ch)
        return found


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


def chain_id_for(chain: str) -> int | None:
    return CHAIN_SLUG_TO_ID.get((chain or "").lower())


def _symbols_from_underlying(underlying: Any) -> tuple[str, str, str, str, str]:
    rows = underlying if isinstance(underlying, list) else []
    dicts = [item for item in rows if isinstance(item, dict)]
    if len(dicts) >= 2:
        t0 = str(dicts[0].get("symbol") or "UNK").upper()
        t1 = str(dicts[1].get("symbol") or "UNK").upper()
        a0 = str(dicts[0].get("address") or "")
        a1 = str(dicts[1].get("address") or "")
        return t0, t1, f"{t0}/{t1}", a0, a1
    return "UNK", "UNK", "", "", ""


def _token_prices(underlying: Any) -> tuple[float | None, float | None]:
    rows = [item for item in (underlying or []) if isinstance(item, dict)]
    prices = [_num(t.get("price")) or _num(t.get("referencePrice")) or None for t in rows[:2]]
    return (prices[0], prices[1]) if len(prices) == 2 else (None, None)


def v4_pool_id(item: dict[str, Any]) -> str | None:
    """Uniswap V4 pools on a network share one contract; only the pool id in the item id is unique."""
    match = _V4_POOL_ID.search(str(item.get("id") or ""))
    return match.group(1).lower() if match else None


def _pool_address(chain: str, pool: dict[str, Any], farm_addr: str) -> str | None:
    for raw in (pool.get("address"), pool.get("poolId"), farm_addr):
        if is_valid_pool_contract(chain, raw):
            return str(raw)
    return None


def _fee_decimal(fee_raw: Any) -> float | None:
    if fee_raw in (None, ""):
        return None
    fv = _num(fee_raw)
    if fv >= 100:
        return fv / 1_000_000.0
    if fv > 1:
        return fv / 10_000.0
    if fv > 0:
        return fv
    return None


def _age_days(created: Any) -> float | None:
    if not created:
        return None
    try:
        dt = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 86400.0)
    except (TypeError, ValueError):
        return None


def _prior_week_apr(option: dict[str, Any]) -> float | None:
    trends = option.get("yieldTrends") if isinstance(option.get("yieldTrends"), dict) else {}
    baselines = trends.get("baselines") if isinstance(trends.get("baselines"), dict) else {}
    prior = baselines.get("7") if isinstance(baselines.get("7"), dict) else {}
    apr = prior.get("avgApr")
    if apr is None:
        return None
    try:
        return float(apr)
    except (TypeError, ValueError):
        return None


def _as_of(option: dict[str, Any]) -> str | None:
    trends = option.get("yieldTrends") if isinstance(option.get("yieldTrends"), dict) else {}
    raw = trends.get("asOf")
    return str(raw) if raw else None


def _component_aprs(option: dict[str, Any]) -> tuple[float, float, bool]:
    """Return (fee_apr, reward_apr, additive_on_same_route)."""
    basis = option.get("aprBasis") if isinstance(option.get("aprBasis"), dict) else {}
    components = basis.get("components") if isinstance(basis.get("components"), list) else []
    fee = 0.0
    reward = 0.0
    kinds: set[str] = set()
    for comp in components:
        if not isinstance(comp, dict):
            continue
        kind = str(comp.get("kind") or "")
        apr = _num(comp.get("aprPercent"))
        kinds.add(kind)
        if kind == "swapFees":
            fee += apr
        elif kind in {"staking", "sourcePublishedRewards", "offChainRewards"}:
            reward += apr
    avg = _num(option.get("avgApr") or option.get("apr"))
    if fee <= 0 and reward <= 0 and avg > 0:
        if str(option.get("kind") or "") == "lp-stake":
            reward = avg
        else:
            fee = avg
    additive = "swapFees" in kinds and bool(kinds & {"staking", "sourcePublishedRewards", "offChainRewards"})
    return fee, reward, additive


def _verify_gauge(option: dict[str, Any]) -> bool:
    """True when weekly on-chain rewards roughly reconcile to the quoted APR."""
    if str(option.get("kind") or "") != "lp-stake":
        return True
    rewards = option.get("weeklyRewards") if isinstance(option.get("weeklyRewards"), list) else []
    onchain = [r for r in rewards if isinstance(r, dict) and r.get("type") == "onchain"]
    if not onchain:
        return False
    active = _num(option.get("activeLiquidity"))
    quoted = _num(option.get("avgApr") or option.get("apr"))
    if active <= 0 or quoted <= 0:
        return False
    usd = 0.0
    for row in onchain:
        usd += _num(row.get("amountUsd"))
        token = row.get("token") if isinstance(row.get("token"), dict) else {}
        valuation = token.get("valuation") if isinstance(token.get("valuation"), dict) else {}
        if valuation.get("status") not in (None, "supported"):
            return False
    if usd <= 0:
        return False
    implied = (usd / active) * 36500.0 / 7.0
    return abs(implied - quoted) <= max(1.0, quoted * 0.08)


def infer_farm_type(protocol_id: str, kind: str, farm_type: str) -> str:
    pid = (protocol_id or "").lower()
    ftype = (farm_type or "").upper()
    staked = kind == "lp-stake"
    if pid == "aero" or ftype == "AERO_CL_GAUGE":
        # Live VFAT currently exposes only the Aero CL gauge replay variant.
        return "aero_cl_gauge"
    if pid == "aerodrome" or "SLIPSTREAM" in ftype:
        return "slipstream_staked" if staked else "slipstream_unstaked"
    return "uniswap_v3"


def _base_record(
    *,
    chain: str,
    chain_id: int | None,
    dex: str,
    pair: str,
    t0: str,
    t1: str,
    addr: str | None,
    tvl: float,
    fee_dec: float | None,
    proto_url: str,
) -> dict[str, Any]:
    search = pair.replace(" ", "%20")
    vfat_url = proto_url if proto_url.startswith("http") else f"https://vfat.io/yield?search={search}"
    return {
        "source": "vfat",
        "category": CATEGORY_CLMM,
        "pool_id": f"vfat:{chain}:{addr or pair}",
        "chain": chain,
        "chain_id": chain_id,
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
        "fee_source": "vfat",
        "fee_estimated": False,
        "vfat_supported": True,
        "vfat_url": vfat_url,
        "outlier": False,
        "wash_trade_flag": False,
        "is_ve33_dex": is_ve33_dex(dex, name=pair),
    }


def opportunity_record(item: dict[str, Any]) -> dict[str, Any] | None:
    """Parse one /v4/yield-opportunities item into a scanner record."""
    pool = item.get("pool") if isinstance(item.get("pool"), dict) else {}
    options = [o for o in (item.get("options") or []) if isinstance(o, dict) and not o.get("isKilled")]
    if not options:
        return None
    chain_id = item.get("chainId")
    chain = _chain_slug(chain_id)
    t0, t1, pair, a0, a1 = _symbols_from_underlying(pool.get("underlying"))
    if not pair:
        pair = str(pool.get("symbol") or "")
    if not pair or pair in ("UNK/UNK", "/"):
        return None
    tvl = _num(pool.get("totalLiquidity"))
    if tvl < _MIN_TVL:
        return None
    farm_addr = str(pool.get("address") or "")
    addr = v4_pool_id(item) or _pool_address(chain, pool, farm_addr)
    lp_opts = [o for o in options if o.get("kind") == "lp"]
    stake_opts = [o for o in options if o.get("kind") == "lp-stake"]
    display_id = item.get("displayOptionId")
    display = next((o for o in options if o.get("id") == display_id), options[0])
    proto = display.get("protocol") if isinstance(display.get("protocol"), dict) else {}
    dex = str(proto.get("name") or proto.get("id") or "vfat")
    proto_url = str(proto.get("url") or "")

    fee_apr = 0.0
    reward_apr = 0.0
    additive = False
    fee_source_label = None
    band_src = display
    prior = None
    as_of = None
    gauge_ok = True
    farm_type = str(display.get("type") or "")
    protocol_id = str(proto.get("id") or "")
    kind = str(display.get("kind") or "lp")

    if lp_opts:
        lp = max(lp_opts, key=lambda o: _num(o.get("avgApr")))
        fee_apr, lp_reward, additive = _component_aprs(lp)
        if additive:
            reward_apr = lp_reward
        fee_src = lp.get("feeIncomeSources") if isinstance(lp.get("feeIncomeSources"), dict) else {}
        fee_source_label = fee_src.get("weekly") or fee_src.get("daily")
        band_src = lp
        prior = _prior_week_apr(lp)
        as_of = _as_of(lp)
        farm_type = str(lp.get("type") or farm_type)
        protocol_id = str((lp.get("protocol") or {}).get("id") or protocol_id)
        kind = "lp"
    if stake_opts:
        st = max(stake_opts, key=lambda o: _num(o.get("avgApr")))
        st_fee, st_reward, st_add = _component_aprs(st)
        gauge_ok = _verify_gauge(st)
        if lp_opts:
            # Exclusive split: do not add gauge APR onto direct LP fees.
            reward_apr = st_reward if st_reward > 0 else _num(st.get("avgApr"))
            if reward_apr > fee_apr:
                # The gauge is the quoted route, so its own band and history must scale it.
                band_src = st
                prior = _prior_week_apr(st)
                as_of = _as_of(st)
        else:
            fee_apr = st_fee
            reward_apr = st_reward if st_reward > 0 else _num(st.get("avgApr"))
            additive = st_add
            band_src = st
            prior = _prior_week_apr(st)
            as_of = _as_of(st)
            farm_type = str(st.get("type") or farm_type)
            protocol_id = str((st.get("protocol") or {}).get("id") or protocol_id)
            kind = "lp-stake"
        if not lp_opts:
            fee_src = st.get("feeIncomeSources") if isinstance(st.get("feeIncomeSources"), dict) else {}
            fee_source_label = fee_src.get("weekly") or fee_src.get("daily")

    if fee_apr + reward_apr <= 0:
        return None
    if max(fee_apr, reward_apr, fee_apr + reward_apr) > _MAX_ROUTE_APR:
        return None

    rec = _base_record(
        chain=chain,
        chain_id=int(chain_id) if str(chain_id).isdigit() else chain_id_for(chain),
        dex=dex,
        pair=pair,
        t0=t0,
        t1=t1,
        addr=addr,
        tvl=tvl,
        fee_dec=_fee_decimal(pool.get("currentFee") or pool.get("fee")),
        proto_url=proto_url,
    )
    rec["token0_address"] = a0
    rec["token1_address"] = a1
    rec["token0_price_usd"], rec["token1_price_usd"] = _token_prices(pool.get("underlying"))
    from app.core.wide import FULL_RANGE_TYPES

    if pool.get("type") == "stable":
        rec["pool_type"] = "stable"
    elif pool.get("type") == "volatile" and farm_type.upper() in FULL_RANGE_TYPES:
        rec["pool_type"] = "volatile"
    vol7 = _num(pool.get("volumeUsd7d"))
    rec["vol_24h_usd"] = vol7 / 7.0 if vol7 > 0 else 0.0
    rec["volume_usd_7d"] = vol7
    rec["direct_fee_apr"] = round(fee_apr, 4)
    rec["gauge_reward_apr"] = round(reward_apr, 4)
    rec["fee_apr"] = rec["direct_fee_apr"]
    rec["reward_apr"] = rec["gauge_reward_apr"]
    rec["apy_base"] = rec["direct_fee_apr"]
    rec["apy_reward"] = rec["gauge_reward_apr"]
    rec["route_additive"] = bool(additive and not (lp_opts and stake_opts))
    rec["routes_exclusive"] = bool(lp_opts and stake_opts) or (
        bool(stake_opts) and not additive and (is_ve33_dex(dex) or "GAUGE" in farm_type.upper())
    )
    if rec["route_additive"]:
        rec["routes_exclusive"] = False
    rec["gauge_only"] = bool(stake_opts and not lp_opts)
    rec["deposit_kind"] = kind
    rec["vfat_farm_type"] = farm_type
    rec["vfat_protocol_id"] = protocol_id
    rec["replay_farm_type"] = infer_farm_type(protocol_id, "lp-stake" if rec["gauge_only"] else kind, farm_type)
    rec["tick_spacing"] = pool.get("tickSpacing")
    rec["active_liquidity_usd"] = _num(band_src.get("activeLiquidity") or display.get("activeLiquidity"))
    rec["fee_income_source"] = fee_source_label
    rec["fee_estimated"] = fee_source_label == "volume-estimate"
    rec["prior_week_apr"] = prior
    rec["yield_as_of"] = as_of
    rec["gauge_unverified"] = bool(stake_opts) and not gauge_ok
    rec["unverified_gauge"] = rec["gauge_unverified"]
    created = item.get("firstSeenAt") or pool.get("createdAt")
    rec["pool_created_at"] = created
    rec["pool_age_days"] = _age_days(created)
    rec["is_new_pool"] = bool(rec["pool_age_days"] is not None and rec["pool_age_days"] < 7)
    rec.update(convert_vfat_band(band_src.get("guaranteedAprPricePercentRange")))
    # The displayed band can belong to the gauge. Fee income must keep the LP route's own band.
    if lp_opts:
        fee_band = convert_vfat_band(lp.get("guaranteedAprPricePercentRange"))
        rec["fee_band_min_pct"] = fee_band.get("apr_band_min_pct")
        rec["fee_band_max_pct"] = fee_band.get("apr_band_max_pct")
        prior_fee = _prior_week_apr(lp)
        fee_now, _reward_now, additive = _component_aprs(lp)
        avg_now = _num(lp.get("avgApr") or lp.get("apr"))
        # Weekly avgApr includes rewards on an additive route. Keep only the fee share.
        if prior_fee is not None and additive and avg_now > 0:
            prior_fee = prior_fee * (fee_now / avg_now)
        rec["fee_prior_week_apr"] = prior_fee
    apply_route_yield(rec)
    rec["effective_apr"] = rec["total_real_apr"]
    return rec


def _farm_record(farm: dict[str, Any]) -> dict[str, Any] | None:
    """Parse one /v4/farms object. Kept for fallback and unit tests."""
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
    chain_id = farm.get("chainId") or farm.get("chain") or farm.get("chain_id")
    chain = _chain_slug(chain_id)
    t0, t1, pair, a0, a1 = _symbols_from_underlying(underlying)
    if not pair or pair in ("UNK/UNK", "/"):
        label = str(pool.get("symbol") or pool.get("name") or farm.get("pair") or farm.get("symbol") or farm.get("name") or "")
        parts = label.replace("-", "/").split("/")
        t0 = (parts[0] if parts else "UNK").upper()
        t1 = (parts[1] if len(parts) > 1 else "UNK").upper()
        pair = label or f"{t0}/{t1}"
    if not pair:
        return None
    lp_apr = _num(snap.get("lpApr") if snap else farm.get("apyBase") or farm.get("feeApr") or farm.get("feeApy"))
    reward_apr = _num(snap.get("stakingApr") if snap else 0) + _num(snap.get("offChainRewardsApr") if snap else 0)
    if reward_apr <= 0:
        reward_apr = _num(farm.get("apyReward") or farm.get("rewardApr") or farm.get("rewardsApr"))
    total = _num(snap.get("apr") if snap else farm.get("apr"))
    kind = str(farm.get("depositOptionKind") or farm.get("kind") or "")
    farm_type = str(farm.get("type") or "")
    if reward_apr <= 0 and total > lp_apr and kind != "lp":
        reward_apr = total - lp_apr
    if lp_apr + reward_apr <= 0 or max(lp_apr, reward_apr) > _MAX_ROUTE_APR:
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
    rec = _base_record(
        chain=chain,
        chain_id=int(chain_id) if str(chain_id).isdigit() else chain_id_for(chain),
        dex=dex,
        pair=pair,
        t0=t0,
        t1=t1,
        addr=addr,
        tvl=tvl,
        fee_dec=_fee_decimal(pool.get("fee") or pool.get("currentFee")),
        proto_url=str(proto.get("url") or ""),
    )
    rec["token0_address"] = a0
    rec["token1_address"] = a1
    rec["direct_fee_apr"] = round(lp_apr, 4)
    rec["gauge_reward_apr"] = round(reward_apr, 4)
    rec["fee_apr"] = rec["direct_fee_apr"]
    rec["reward_apr"] = rec["gauge_reward_apr"]
    rec["apy_base"] = rec["direct_fee_apr"]
    rec["apy_reward"] = rec["gauge_reward_apr"]
    rec["deposit_kind"] = kind or ("lp-stake" if reward_apr > 0 and lp_apr <= 0 else "lp")
    rec["vfat_farm_type"] = farm_type
    rec["vfat_protocol_id"] = str(proto.get("id") or "")
    rec["replay_farm_type"] = infer_farm_type(rec["vfat_protocol_id"], rec["deposit_kind"], farm_type)
    rec["tick_spacing"] = pool.get("tickSpacing")
    rec["active_liquidity_usd"] = _num(snap.get("activeLiquidity") if snap else 0)
    rec["gauge_only"] = rec["deposit_kind"] == "lp-stake" and lp_apr <= 0
    rec["routes_exclusive"] = bool(
        rec["is_ve33_dex"] or "GAUGE" in farm_type.upper() or rec["deposit_kind"] == "lp-stake"
    ) and not (lp_apr > 0 and reward_apr > 0 and rec["deposit_kind"] == "lp" and not rec["is_ve33_dex"])
    if lp_apr > 0 and reward_apr > 0 and rec["deposit_kind"] != "lp-stake" and not rec["is_ve33_dex"]:
        rec["routes_exclusive"] = False
    rec.update(convert_vfat_band(farm.get("guaranteedAprPricePercentRange")))
    apply_route_yield(rec)
    rec["effective_apr"] = rec["total_real_apr"]
    return rec


def merge_farm_routes(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse direct-LP and gauge farms that share a pool address."""
    grouped: dict[str, dict[str, Any]] = {}
    leftovers: list[dict[str, Any]] = []
    for rec in records:
        addr = str(rec.get("pool_address") or "").lower()
        chain = str(rec.get("chain") or "")
        if not addr:
            leftovers.append(rec)
            continue
        key = f"{chain}:{addr}"
        if key not in grouped:
            grouped[key] = dict(rec)
            continue
        cur = grouped[key]
        fee = max(_num(cur.get("direct_fee_apr")), _num(rec.get("direct_fee_apr")))
        reward = max(_num(cur.get("gauge_reward_apr")), _num(rec.get("gauge_reward_apr")))
        exclusive = bool(cur.get("routes_exclusive") or rec.get("routes_exclusive") or (fee > 0 and reward > 0))
        cur["direct_fee_apr"] = fee
        cur["gauge_reward_apr"] = reward
        cur["fee_apr"] = fee
        cur["reward_apr"] = reward
        cur["apy_base"] = fee
        cur["apy_reward"] = reward
        cur["routes_exclusive"] = exclusive
        if rec.get("deposit_kind") == "lp-stake" or cur.get("deposit_kind") == "lp-stake":
            if rec.get("replay_farm_type") and "gauge" in str(rec.get("replay_farm_type")):
                cur["replay_farm_type"] = rec.get("replay_farm_type")
            elif cur.get("replay_farm_type") and "gauge" in str(cur.get("replay_farm_type")):
                pass
            else:
                cur["replay_farm_type"] = rec.get("replay_farm_type") or cur.get("replay_farm_type")
        if rec.get("prior_week_apr") and not cur.get("prior_week_apr"):
            cur["prior_week_apr"] = rec.get("prior_week_apr")
        if rec.get("yield_as_of") and not cur.get("yield_as_of"):
            cur["yield_as_of"] = rec.get("yield_as_of")
        for band_key in (
            "apr_band_min_pct",
            "apr_band_max_pct",
            "apr_band_width_pct",
            "apr_band_label",
            "apr_already_concentrated",
        ):
            if not cur.get(band_key) and rec.get(band_key):
                cur[band_key] = rec.get(band_key)
        apply_route_yield(cur)
        cur["effective_apr"] = cur["total_real_apr"]
        grouped[key] = cur
    return list(grouped.values()) + leftovers


def _keep_best(rows: list[dict[str, Any]], extra: dict[str, Any]) -> None:
    rows.append(extra)
    if len(rows) > _PER_CHAIN_CAP * 2:
        rows.sort(key=lambda p: -float(p.get("effective_apr") or p.get("total_real_apr") or 0))
        del rows[_PER_CHAIN_CAP:]


async def _fetch_opportunities_page(
    chain_id: int,
    page: int,
    sort_key: str,
) -> tuple[list[dict[str, Any]], str | None, dict[str, Any]]:
    query = urlencode(
        {
            "chainId": chain_id,
            "page": page,
            "pageSize": _PAGE_SIZE,
            "sortKey": sort_key,
            "sortDirection": "desc",
            "farmTypes": "concentrated",
            "minTVL": _MIN_TVL_API,
            "aprMode": "avg",
            "rangePercentageConvention": "price",
        }
    )
    url = f"https://api.vfat.io/v4/yield-opportunities?{query}"
    data, err = await safe_get_json_detail(url, retries=1, backoff_s=1.5, timeout_s=20.0)
    if err or not isinstance(data, dict):
        return [], err or "invalid yield-opportunities payload", {}
    items = data.get("items")
    if not isinstance(items, list):
        return [], "yield-opportunities missing items", data
    parsed: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, dict):
            rec = opportunity_record(item)
            if rec:
                parsed.append(rec)
    return parsed, None, data


async def _fetch_chain_opportunities(chain_id: int) -> tuple[list[dict[str, Any]], str | None]:
    kept: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    pages = [("tvl", p) for p in range(1, _PAGES_BY_TVL + 1)] + [("apr", p) for p in range(1, _PAGES_BY_APR + 1)]
    if not pages:
        pages = [("apr", 1)]
    for sort_key, page in pages:
        batch, err, meta = await _fetch_opportunities_page(chain_id, page, sort_key)
        if err:
            errors.append(err)
            if not kept:
                return [], err
            # Keep high-TVL rows already fetched and continue the other sort.
            continue
        for rec in batch:
            key = str(rec.get("pool_address") or rec.get("pool_id") or "").lower()
            prev = kept.get(key)
            if prev is None or _num(rec.get("total_real_apr")) > _num(prev.get("total_real_apr")):
                kept[key] = rec
        if not meta.get("hasNextPage"):
            if sort_key == "apr":
                break
    rows = list(kept.values())
    by_apr = sorted(rows, key=lambda p: -_num(p.get("total_real_apr")))
    by_tvl = sorted(rows, key=lambda p: -_num(p.get("tvl_usd")))
    picked: dict[str, dict[str, Any]] = {}
    for rec in by_apr[:_PER_CHAIN_CAP] + by_tvl[:_PER_CHAIN_CAP]:
        key = str(rec.get("pool_address") or rec.get("pool_id") or "").lower()
        picked[key] = rec
    rows = list(picked.values())
    if not rows:
        return [], errors[0] if errors else f"no opportunities parsed for chain {chain_id}"
    return rows, ("; ".join(errors) if errors else None)


async def _fetch_chain_farms(chain_id: int) -> tuple[list[dict[str, Any]], str | None]:
    """Stream farms and keep only small records. The raw JSON is never held whole."""
    url = f"https://api.vfat.io/v4/farms?chainId={chain_id}"
    from app.clients.rate_limit import cooldown_remaining, note_rate_limit

    if cooldown_remaining(url) > 0:
        return [], f"HTTP 429 cooldown for {url}"
    kept: list[dict[str, Any]] = []
    pump = _FarmPump()
    try:
        client = await get_client()
        async with client.stream("GET", url, timeout=httpx.Timeout(50.0, connect=10.0)) as resp:
            if resp.status_code == 429:
                note_rate_limit(url, resp.headers.get("Retry-After"))
                return [], f"HTTP 429 for {url}"
            if resp.status_code >= 400:
                return [], f"HTTP {resp.status_code} for {url}"
            loop = asyncio.get_running_loop()
            deadline = loop.time() + _READ_BUDGET_S
            async for chunk in resp.aiter_bytes():
                if not chunk:
                    continue
                for farm in pump.feed(chunk.decode("utf-8", "replace")):
                    rec = _farm_record(farm)
                    if rec:
                        _keep_best(kept, rec)
                if loop.time() >= deadline:
                    break
    except Exception as exc:
        if not kept:
            return [], f"{type(exc).__name__}: {exc} ({url})"
    merged = merge_farm_routes(kept)
    if not merged:
        return [], f"no farms parsed for chain {chain_id}"
    merged.sort(key=lambda p: -_num(p.get("total_real_apr")))
    return merged[:_PER_CHAIN_CAP], None


def _cached_chain(chain_id: int) -> list[dict[str, Any]]:
    cached = _CHAIN_CACHE.get(chain_id)
    if not cached:
        return []
    ts, rows = cached
    if time_age(ts) > _CHAIN_CACHE_TTL_S:
        return []
    stale_rows = []
    for row in rows:
        item = dict(row)
        item["stale"] = True
        item["stale_source"] = "vfat"
        stale_rows.append(item)
    return stale_rows


def time_age(ts: float) -> float:
    import time

    return time.time() - ts


def _remember_chain(chain_id: int, rows: list[dict[str, Any]]) -> None:
    import time

    _CHAIN_CACHE[chain_id] = (time.time(), [dict(r) for r in rows])


def _is_rate_limited(err: str | None) -> bool:
    text = (err or "").lower()
    return "429" in text or "cooldown" in text


async def _fetch_chain(chain_id: int) -> tuple[list[dict[str, Any]], str | None, str]:
    rows, err = await _fetch_chain_opportunities(chain_id)
    cached = _cached_chain(chain_id)
    if not rows and cached:
        return cached, f"stale cache after {err}", "stale-cache"
    if not rows and _is_rate_limited(err):
        from app.clients.rate_limit import cooldown_remaining

        wait = cooldown_remaining("https://api.vfat.io/")
        global _WAIT_BUDGET_S
        if 0 < wait <= _WAIT_BUDGET_S:
            await asyncio.sleep(wait)
            _WAIT_BUDGET_S -= wait
            rows, err = await _fetch_chain_opportunities(chain_id)
    if rows:
        _remember_chain(chain_id, rows)
        note = f"opportunities partial: {err}" if err else None
        return rows, note, "yield-opportunities"
    cached = _cached_chain(chain_id)
    if cached:
        return cached, f"stale cache after {err}", "stale-cache"
    if _is_rate_limited(err):
        return [], err, "none"
    farm_rows, farm_err = await _fetch_chain_farms(chain_id)
    if farm_rows:
        _remember_chain(chain_id, farm_rows)
        return farm_rows, f"fallback farms after {err}", "farms"
    return [], farm_err or err, "none"


# Every query is sorted by APR or TVL and has no chain filter. minTVL is thousands of USD.
_GLOBAL_QUERIES: tuple[tuple[dict[str, Any], int], ...] = (
    ({"farmTypes": "concentrated", "sortKey": "apr", "minTVL": 100, "minVolumeUsd7d": 50_000, "minAPR": 5}, 6),
    ({"farmTypes": "concentrated", "sortKey": "tvl", "minTVL": 1000}, 1),
    ({"farmTypes": "volatile", "sortKey": "apr", "minTVL": 50, "minAPR": 3}, 1),
    ({"protocols": "aero,aerodrome,velodrome", "sortKey": "apr", "minTVL": 50, "minAPR": 3}, 3),
)
_GLOBAL_PAGE_SIZE = 200
_GLOBAL_CONCURRENCY = 3


def _parse_global_page(raw: bytes) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int, list[str]]:
    """Reduce a ~2 MB page to small records so raw payloads are never kept together."""
    from app.core import wide

    data = json.loads(raw)
    records: list[dict[str, Any]] = []
    routes: list[dict[str, Any]] = []
    ids: list[str] = []
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        ids.append(str(item.get("id")))
        try:
            record = opportunity_record(item)
            route = wide.best_route(item)
        except (TypeError, ValueError, KeyError, AttributeError, ArithmeticError):
            logger.warning("skipped a malformed VFAT item")
            continue
        if record:
            records.append(record)
        if route:
            routes.append(route)
    return records, routes, int(_num(data.get("total"))), ids


async def _fetch_global_page(params: dict[str, Any], page: int, gate: asyncio.Semaphore):
    from app.clients.rate_limit import cooldown_remaining, note_rate_limit

    query = {
        "page": page,
        "pageSize": _GLOBAL_PAGE_SIZE,
        "sortDirection": "desc",
        "aprMode": "avg",
        "rangePercentageConvention": "price",
        **params,
    }
    url = f"https://api.vfat.io/v4/yield-opportunities?{urlencode(query)}"
    async with gate:
        if cooldown_remaining(url) > 0:
            return [], [], 0, [], "HTTP 429 cooldown for VFAT"
        try:
            client = await get_client()
            resp = await client.get(url, timeout=httpx.Timeout(30.0, connect=10.0))
            if resp.status_code == 429:
                note_rate_limit(url, resp.headers.get("Retry-After"))
                return [], [], 0, [], "HTTP 429 for VFAT"
            if resp.status_code >= 400:
                return [], [], 0, [], f"HTTP {resp.status_code} for VFAT"
            parsed = await asyncio.to_thread(_parse_global_page, resp.content)
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            return [], [], 0, [], f"{type(exc).__name__} for VFAT"
    return (*parsed, None)


async def fetch_global() -> tuple[list[dict[str, Any]], str | None]:
    """Fetch every network at once, publish the wide-range ranking, return scanner records."""
    from app.core import wide

    gate = asyncio.Semaphore(_GLOBAL_CONCURRENCY)
    first = await asyncio.gather(*(_fetch_global_page(params, 1, gate) for params, _ in _GLOBAL_QUERIES))
    rest = []
    for (params, max_pages), result in zip(_GLOBAL_QUERIES, first):
        pages = min(max_pages, -(-result[2] // _GLOBAL_PAGE_SIZE))
        rest += [_fetch_global_page(params, page, gate) for page in range(2, pages + 1)]
    results = [*first, *await asyncio.gather(*rest)]

    records: dict[str, dict[str, Any]] = {}
    routes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page_records, page_routes, _, ids, _ in results:
        seen.update(ids)
        routes += page_routes
        for rec in page_records:
            key = f"{rec['chain']}:{str(rec.get('pool_address') or rec.get('pool_id')).lower()}"
            records.setdefault(key, rec)
    errors = [r[4] for r in results if r[4]]
    wide.publish(routes, scanned=len(seen), complete=not errors)
    return list(records.values()), (f"partial: {errors[0]}" if errors else None)


async def scan_vfat() -> tuple[list[dict[str, Any]], str | None]:
    global _last_scan_error, _last_scan_count, _last_scan_detail, _WAIT_BUDGET_S
    _WAIT_BUDGET_S = 90.0
    pools, err = await fetch_global()
    sources: dict[str, str] = {"all": "yield-opportunities"} if pools else {}
    errors = [err] if err else []
    if pools:
        by_chain: dict[int, list[dict[str, Any]]] = {}
        for rec in pools:
            by_chain.setdefault(int(rec.get("chain_id") or 0), []).append(rec)
        if not err:
            for chain_id in VFAT_CHAIN_IDS:
                if by_chain.get(chain_id):
                    _remember_chain(chain_id, by_chain[chain_id])
    else:
        for chain_id in VFAT_CHAIN_IDS:
            batch, chain_err, source = await _fetch_chain(chain_id)
            sources[str(chain_id)] = source
            if chain_err:
                errors.append(f"{chain_id}: {chain_err}")
            pools.extend(batch)
            await asyncio.sleep(1.2)
    pools.sort(key=lambda p: -_num(p.get("total_real_apr")))
    _last_scan_count = len(pools)
    _last_scan_detail = {"sources": sources, "errors": errors}
    _last_scan_error = "; ".join(errors) if errors else None
    if not pools:
        _last_scan_error = _last_scan_error or "vfat API unavailable"
    return pools, _last_scan_error
