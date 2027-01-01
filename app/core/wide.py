"""Rank LP routes for wide ranges, on every network VFAT covers.

Quoted APRs cannot be compared directly: each one belongs to a different
average range. Every route is converted to the same width, and the expected
loss from price movement is subtracted:

    apr(width)  = safe_apr * conc(width) / conc(quoted band)
    drag(width) = sigma^2 / 8 * conc(width)
    net(width)  = apr(width) - drag(width)

``conc`` is liquidity versus a full-range position of equal value. ``drag`` is
the standard loss-versus-rebalancing rate of an in-range constant-product
position. ``safe_apr`` is the lower of today's APR and last week's, so a
one-day spike cannot carry a pool to the top. These are estimates.

The quoted band follows the liquidity at the current price, which can change
several-fold within minutes. One reading cannot show that, so each pool is also
compared with its own readings from the last day.
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from typing import Any

from app.core.calculator import liquidity_ratio
from app.core.price_band import convert_vfat_band
from app.core.rebalance import gas_usd_for

WIDTHS: dict[str, tuple[float, float] | None] = {
    "w25": (-25.0, 25.0),
    "w50": (-50.0, 50.0),
    "full": None,
}
DEFAULT_WIDTH = "w50"

# Constant-product pools whose deposits are spread over every price. Bin-based
# AMMs (Metric, Liquidity Book) also report "volatile" but are not full range.
FULL_RANGE_TYPES = frozenset({"AERODROME_V2", "AERODROME_V2_LP", "EQUALIZER"})
MAJORS = frozenset(
    "ETH WETH BTC WBTC CBBTC BTCB TBTC LBTC UBTC SOL WSOL BNB WBNB HYPE WHYPE CBHYPE AVAX WAVAX "
    "POL WPOL WSTETH CBETH WEETH RETH KHYPE UETH AERO".split()
)

SPIKE_RATIO = 2.5
MIN_ACTIVE_USD = 50_000.0
MIN_TVL_USD = 100_000.0
MIN_AGE_DAYS = 30.0
STALE_HOURS = 6.0
MAX_VOLUME_TO_TVL = 12.0
MAX_APR = 5000.0
MIN_SAFE_APR = 2.0
_KEEP_MISSING_S = 3600.0
_WATCH_S = 24 * 3600.0
UNSTABLE_RATIO = 1.5
# Most pools lose money at a wide range. Only the least bad are sent to the browser.
_MAX_LOSS_ROWS = 250

AERO_FAMILY = frozenset({"aero", "aerodrome", "velodrome"})
_TIER_ORDER = {"strong": 0, "watch": 1, "loss": 2}


def _num(value: Any) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def concentration(lower_pct: float | None, upper_pct: float | None) -> float:
    """Liquidity versus full range for a band given as percent moves from spot."""
    if lower_pct is None or upper_pct is None:
        return 1.0
    return liquidity_ratio(max(1e-9, 1.0 + lower_pct / 100.0), 1.0 + upper_pct / 100.0, 1.0)


def drag_pct(sigma_pct: float, conc: float) -> float:
    """Expected yearly loss to price movement, in percent of the position."""
    return (sigma_pct / 100.0) ** 2 / 8.0 * conc * 100.0


def exit_probability(
    lower_pct: float | None,
    upper_pct: float | None,
    sigma_pct: float,
    days: float = 30.0,
) -> float:
    """Chance that a driftless log-normal price touches either bound within ``days``."""
    if lower_pct is None or upper_pct is None or sigma_pct <= 0:
        return 0.0
    sd = sigma_pct / 100.0 * math.sqrt(days / 365.0)
    total = 0.0
    for edge in (1.0 + lower_pct / 100.0, 1.0 + upper_pct / 100.0):
        if edge <= 0:
            continue
        total += math.erfc(abs(math.log(edge)) / sd / math.sqrt(2.0))
    return min(1.0, total)


def _baseline(option: dict[str, Any], days: str) -> float | None:
    trends = option.get("yieldTrends") or {}
    row = (trends.get("baselines") or {}).get(days) or {}
    return _num(row.get("avgApr"))


def _hours_since(raw: Any) -> float | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0


def _pair_kind(tokens: list[dict[str, Any]]) -> str:
    tags = [set(t.get("tags") or []) for t in tokens]
    if any("stock" in t for t in tags):
        return "stock"
    stable = ["stablecoin" in t for t in tags]
    major = ["bluechip" in t or str(tok.get("symbol") or "").upper() in MAJORS for t, tok in zip(tags, tokens)]
    if all(stable):
        return "stable"
    if all(s or m for s, m in zip(stable, major)):
        return "major"
    return "alt"


def _is_full_range(pool: dict[str, Any], option: dict[str, Any]) -> bool | None:
    """True for constant product, False for a tick range, None when neither applies."""
    kind = pool.get("type")
    if kind == "volatile":
        return True if str(option.get("type") or "").upper() in FULL_RANGE_TYPES else None
    if kind == "concentrated":
        position = (option.get("capabilities") or {}).get("position")
        return False if position in (None, "concentrated") else None
    return None


def _evaluate(
    safe_apr: float,
    conc_quoted: float,
    sigma: float,
    lower: float | None,
    upper: float | None,
) -> dict[str, float]:
    conc = concentration(lower, upper)
    apr = safe_apr * conc / conc_quoted
    drag = drag_pct(sigma, conc)
    return {
        "conc": round(conc, 3),
        "apr": round(apr, 1),
        "drag": round(drag, 1),
        "net": round(apr - drag, 1),
        "exit30": round(exit_probability(lower, upper, sigma), 3),
    }


def route_row(item: dict[str, Any], option: dict[str, Any]) -> dict[str, Any] | None:
    """Evaluate one deposit route, or None when it cannot be compared fairly."""
    from app.clients.vfat import _age_days, _chain_slug, _fee_decimal, _verify_gauge, v4_pool_id

    pool = item.get("pool") or {}
    full = _is_full_range(pool, option)
    tokens = [t for t in (pool.get("underlying") or []) if isinstance(t, dict)]
    if full is None or len(tokens) != 2 or option.get("isKilled"):
        return None
    corr = pool.get("assetCorrelation") or {}
    sigma = _num(corr.get("relativeRealizedVolatilityAnnualizedPercent"))
    apr_now = _num(option.get("avgApr"))
    apr_week = _baseline(option, "7")
    if sigma is None or apr_now is None or apr_week is None or not 0 < apr_now <= MAX_APR:
        return None
    safe = min(apr_now, apr_week)
    if safe < MIN_SAFE_APR:
        return None
    band = {} if full else convert_vfat_band(option.get("guaranteedAprPricePercentRange"))
    lower, upper = band.get("apr_band_min_pct"), band.get("apr_band_max_pct")
    if not full and (lower is None or upper is None or not lower < 0 < upper):
        return None
    conc_quoted = concentration(lower, upper)
    if conc_quoted <= 0:
        return None

    tvl = _num(pool.get("totalLiquidity")) or 0.0
    active = _num(option.get("activeLiquidity")) or 0.0
    volume7 = _num(pool.get("volumeUsd7d")) or 0.0
    apr_month = _baseline(option, "30")
    age_days = _age_days(item.get("firstSeenAt") or pool.get("createdAt"))
    income = (option.get("feeIncomeSources") or {}).get("weekly")
    staked = option.get("kind") == "lp-stake"
    data_age = _hours_since((option.get("yieldTrends") or {}).get("asOf"))

    flags: list[str] = []
    if apr_week <= 0 or apr_now > SPIKE_RATIO * apr_week:
        flags.append("spike")
    elif apr_now * SPIKE_RATIO < apr_week:
        flags.append("cooling")
    if apr_month is not None and apr_week > 3.0 * apr_month:
        flags.append("recent_rise")
    if not staked and income in {"volume-estimate", "unavailable"}:
        flags.append("estimated_fees")
    if active < MIN_ACTIVE_USD or tvl < MIN_TVL_USD:
        flags.append("thin")
    if any((t.get("valuation") or {}).get("status") != "supported" for t in tokens):
        flags.append("token_risk")
    if staked and not _verify_gauge(option):
        flags.append("gauge_unverified")
    if data_age is not None and data_age > STALE_HOURS:
        flags.append("stale")
    if age_days is not None and age_days < MIN_AGE_DAYS:
        flags.append("new_pool")
    if tvl > 0 and volume7 / 7.0 / tvl > MAX_VOLUME_TO_TVL:
        flags.append("wash")

    move = next(
        (m for m in corr.get("relativePriceMovePercentiles") or [] if m.get("horizonHours") == 168),
        {},
    )
    widths = {"full": _evaluate(safe, conc_quoted, sigma, None, None)}
    if full:
        widths.update({key: widths["full"] for key in ("w25", "w50", "band")})
    else:
        for key, bounds in WIDTHS.items():
            if bounds:
                widths[key] = _evaluate(safe, conc_quoted, sigma, *bounds)
        widths["band"] = _evaluate(safe, conc_quoted, sigma, lower, upper)

    if widths["full"]["apr"] <= drag_pct(sigma, 1.0):
        tier = "loss"
    elif flags:
        tier = "watch"
    else:
        tier = "strong"

    chain = _chain_slug(item.get("chainId"))
    protocol = option.get("protocol") or {}
    t0, t1 = (str(t.get("symbol") or "?") for t in tokens)
    return {
        "id": f"wide:{option.get('id') or item.get('id')}:{option.get('kind')}",
        "pool_address": v4_pool_id(item) or pool.get("address"),
        "chain": chain,
        "pair": f"{t0}/{t1}",
        "kind": _pair_kind(tokens),
        "dex": protocol.get("name") or protocol.get("id") or "VFAT",
        "protocol": protocol.get("id") or "",
        "route": "gauge" if staked else "fees",
        "full_range": full,
        "tier": tier,
        "flags": flags,
        "apr_now": round(apr_now, 2),
        "apr_week": round(apr_week, 2),
        "apr_month": None if apr_month is None else round(apr_month, 2),
        "safe_apr": round(safe, 2),
        "band": None if full else [round(lower, 2), round(upper, 2)],
        "conc_quoted": round(conc_quoted, 4),
        "sigma": round(sigma, 1),
        "move7": [_num(move.get("p95DownMovePercent")), _num(move.get("p95UpMovePercent"))] if move else None,
        "tvl": round(tvl),
        "active": round(active),
        "volume7": round(volume7),
        "age_days": None if age_days is None else round(age_days),
        "fee": _fee_decimal(pool.get("currentFee") or pool.get("fee")),
        "gas": round(gas_usd_for(chain) * 2.0, 2),
        "widths": {key: widths[key] for key in ("w25", "w50", "full", "band")},
    }


def _rank(row: dict[str, Any]) -> tuple[int, float]:
    return _TIER_ORDER[row["tier"]], -row["widths"][DEFAULT_WIDTH]["net"]


def best_route(item: dict[str, Any]) -> dict[str, Any] | None:
    """Return the best route of a pool with its plan record attached as ``_plan``."""
    from app.clients.vfat import opportunity_record

    scored = [
        (row, option)
        for option in item.get("options") or []
        if isinstance(option, dict) and (row := route_row(item, option))
    ]
    if not scored:
        return None
    row, option = min(scored, key=lambda pair: _rank(pair[0]))
    plan = opportunity_record({**item, "options": [option], "displayOptionId": option.get("id")})
    if not plan:
        return None
    # Plans use the same conservative APR that ranked the pool.
    ratio = row["safe_apr"] / row["apr_now"]
    for key in ("direct_fee_apr", "gauge_reward_apr"):
        plan[key] = round(float(plan.get(key) or 0) * ratio, 4)
    for key, source in (("fee_apr", "direct_fee_apr"), ("apy_base", "direct_fee_apr")):
        plan[key] = plan[source]
    plan["reward_apr"] = plan["apy_reward"] = plan["gauge_reward_apr"]
    plan["uid"] = row["id"]
    plan["apr_basis"] = "min_now_week"
    row["_plan"] = plan
    return row


_ROWS: dict[str, dict[str, Any]] = {}
_PLANS: dict[str, dict[str, Any]] = {}
_READINGS: dict[tuple[str, str], list[tuple[float, float]]] = {}
_state: dict[str, Any] = {"updated_at": None, "scanned": 0, "watched_since": None}


def _note_reading(row: dict[str, Any], now: float) -> None:
    """Flag a pool whose full-range income rate swung too much within the last day."""
    key = (row["chain"], row["pool_address"])
    rate = row["safe_apr"] / row["conc_quoted"]
    readings = [r for r in _READINGS.get(key, []) if now - r[0] <= _WATCH_S]
    # VFAT refreshes slower than the scan, so only changes are kept.
    if not readings or not math.isclose(readings[-1][1], rate, rel_tol=0.02):
        readings.append((now, rate))
    _READINGS[key] = readings
    rates = [r[1] for r in readings]
    if max(rates) > UNSTABLE_RATIO * min(rates):
        row["flags"] = [*row["flags"], "unstable"]
        if row["tier"] == "strong":
            row["tier"] = "watch"


def publish(rows: list[dict[str, Any]], *, scanned: int, complete: bool) -> bool:
    """Replace the ranking. A partial fetch keeps recent rows it did not see."""
    if not rows:
        return False
    now = time.time()
    fresh: dict[str, dict[str, Any]] = {}
    plans: dict[str, dict[str, Any]] = {}
    for row in rows:
        clean = {k: v for k, v in row.items() if k != "_plan"}
        clean["seen_at"] = int(now)
        previous = fresh.get(row["id"])
        if previous is None or _rank(clean) < _rank(previous):
            fresh[row["id"]] = clean
            plans[row["id"]] = row["_plan"]
    for clean in fresh.values():
        _note_reading(clean, now)
    current = {(r["chain"], r["pool_address"]) for r in fresh.values()}
    for key in [k for k, r in _READINGS.items() if k not in current and now - r[-1][0] > _WATCH_S]:
        del _READINGS[key]
    if not complete:
        pools = {(r["chain"], r["pool_address"]) for r in fresh.values()}
        for key, old in _ROWS.items():
            if (old["chain"], old["pool_address"]) in pools or now - old["seen_at"] > _KEEP_MISSING_S:
                continue
            fresh[key] = old
            plans[key] = _PLANS[key]
    _ROWS.clear()
    _ROWS.update(sorted(fresh.items(), key=lambda kv: _rank(kv[1])))
    _PLANS.clear()
    _PLANS.update(plans)
    _state["watched_since"] = _state["watched_since"] or now
    _state["updated_at"] = datetime.now(timezone.utc).isoformat()
    _state["scanned"] = scanned if complete else max(scanned, len(fresh))
    return True


def payload_version() -> str | None:
    return _state["updated_at"]


def payload() -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    losses = 0
    for row in _ROWS.values():
        if row["tier"] == "loss" and row["protocol"] not in AERO_FAMILY:
            losses += 1
            if losses > _MAX_LOSS_ROWS:
                continue
        rows.append(row)
    return {
        "updated_at": _state["updated_at"],
        "scanned": _state["scanned"],
        "watched_minutes": round((time.time() - _state["watched_since"]) / 60) if _state["watched_since"] else 0,
        "default_width": DEFAULT_WIDTH,
        "counts": {tier: sum(r["tier"] == tier for r in _ROWS.values()) for tier in _TIER_ORDER},
        "chains": sorted({r["chain"] for r in _ROWS.values()}),
        "rows": rows,
    }


def plan_pool(row_id: str = "", *, address: str = "") -> dict[str, Any] | None:
    plan = _PLANS.get(row_id)
    if plan is None and address:
        wanted = address.lower()
        plan = next((p for p in _PLANS.values() if str(p.get("pool_address") or "").lower() == wanted), None)
    return dict(plan) if plan else None


def reset() -> None:
    _ROWS.clear()
    _PLANS.clear()
    _READINGS.clear()
    _state.update(updated_at=None, scanned=0, watched_since=None)
