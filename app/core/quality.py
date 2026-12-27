"""Stability and quality labels for scanned pools."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

STALE_HOURS = 2.0
NEW_POOL_DAYS = 14.0
THIN_TVL_USD = 100_000.0
THIN_ACTIVE_USD = 50_000.0
SPIKE_MULT = 3.0
DROP_MULT = 1.0 / 3.0


def _f(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_ts(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def assess_quality(pool: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """Attach quality flags. Pools stay visible unless the optional filter is on."""
    now = now or datetime.now(timezone.utc)
    flags: list[str] = []
    labels: list[str] = []

    current = _f(pool.get("total_real_apr") if pool.get("total_real_apr") is not None else pool.get("net_apr"))
    prior = _f(pool.get("prior_week_apr"))
    vs_prior = None
    if current is not None and prior is not None and prior > 0:
        vs_prior = current / prior
        pool["apr_vs_prior_week"] = round(vs_prior, 3)
        if vs_prior >= SPIKE_MULT:
            flags.append("apr_spike")
            labels.append("[APR SPIKE]")
        elif vs_prior <= DROP_MULT:
            flags.append("apr_drop")
            labels.append("[APR DROP]")
    else:
        pool["apr_vs_prior_week"] = None

    as_of = _parse_ts(pool.get("yield_as_of") or pool.get("vfat_as_of"))
    if as_of is not None:
        age_h = (now - as_of).total_seconds() / 3600.0
        pool["yield_age_hours"] = round(age_h, 2)
        if age_h > STALE_HOURS:
            flags.append("stale")
            labels.append("[STALE]")
    else:
        pool["yield_age_hours"] = None

    age_days = _f(pool.get("pool_age_days"))
    if pool.get("is_new_pool") or (age_days is not None and age_days < NEW_POOL_DAYS):
        flags.append("new_pool")
        labels.append("[NEW POOL]")

    tvl = _f(pool.get("tvl_usd")) or 0.0
    active = _f(pool.get("active_liquidity_usd"))
    if tvl < THIN_TVL_USD or (active is not None and active < THIN_ACTIVE_USD):
        flags.append("thin_liquidity")
        labels.append("[THIN LIQ]")

    fee_src = str(pool.get("fee_income_source") or "")
    estimated = bool(pool.get("fee_estimated")) or fee_src in {"volume-estimate", "estimated"}
    measured = str(pool.get("fee_source") or "") in {"vfat", "defillama"} and fee_src == "recorded"
    if (estimated or str(pool.get("fee_source") or pool.get("source") or "") == "geckoterminal") and not measured:
        flags.append("estimated_fees")
        labels.append("[EST FEES]")

    if pool.get("unverified_gauge") or pool.get("gauge_unverified"):
        flags.append("unverified_gauge")
        labels.append("[UNVERIFIED GAUGE]")

    # Preserve order, drop duplicates.
    seen: set[str] = set()
    uniq_flags: list[str] = []
    uniq_labels: list[str] = []
    for flag, label in zip(flags, labels):
        if flag in seen:
            continue
        seen.add(flag)
        uniq_flags.append(flag)
        uniq_labels.append(label)

    pool["quality_flags"] = uniq_flags
    pool["quality_labels"] = uniq_labels
    pool["quality_ok"] = not uniq_flags
    return pool


def passes_quality_filter(pool: dict[str, Any]) -> bool:
    return bool(pool.get("quality_ok", True))
