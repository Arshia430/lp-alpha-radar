"""Shared profit breakdown for estimates, historical replays, and realized wallet results."""

from __future__ import annotations

from typing import Any, Literal

ResultKind = Literal["estimate", "historical", "realized"]


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if n != n:  # NaN
        return None
    return n


def profit_breakdown(
    *,
    capital_usd: float,
    fees_usd: float | None,
    rewards_usd: float | None,
    price_change_usd: float | None,
    gas_usd: float | None,
    swap_usd: float | None,
    hedge_funding_usd: float | None = None,
    hedge_trading_usd: float | None = None,
    hodl_usd: float | None = None,
    kind: ResultKind,
    verified: bool,
    missing: list[str] | None = None,
    notes: list[str] | None = None,
) -> dict[str, Any]:
    """Build a dollar and percent profit card.

    ``price_change_usd`` is LP principal movement versus the starting capital
    (impermanent loss / inventory change), not a second fee number.
    Missing inputs stay missing and reduce coverage instead of being treated as zero
    in the headline when they are required for that result kind.
    """
    missing_fields = list(missing or [])
    parts = {
        "fees_usd": _num(fees_usd),
        "rewards_usd": _num(rewards_usd),
        "price_change_usd": _num(price_change_usd),
        "gas_usd": _num(gas_usd),
        "swap_usd": _num(swap_usd),
        "hedge_funding_usd": _num(hedge_funding_usd),
        "hedge_trading_usd": _num(hedge_trading_usd),
    }
    required = ["fees_usd", "price_change_usd"]
    if kind == "realized":
        required.extend(["gas_usd"])
    incomplete = [k for k in required if parts[k] is None]
    for key in incomplete:
        if key not in missing_fields:
            missing_fields.append(key)

    def add(total: float, value: float | None, sign: float = 1.0) -> float:
        return total if value is None else total + sign * value

    net = 0.0
    net = add(net, parts["fees_usd"])
    net = add(net, parts["rewards_usd"])
    net = add(net, parts["price_change_usd"])
    net = add(net, parts["gas_usd"], -1.0)
    net = add(net, parts["swap_usd"], -1.0)
    net = add(net, parts["hedge_funding_usd"])
    net = add(net, parts["hedge_trading_usd"])
    capital = float(capital_usd or 0.0)
    pct = (net / capital * 100.0) if capital > 0 and not incomplete else None
    hodl = _num(hodl_usd)
    vs_hodl = None if hodl is None or incomplete else net - hodl
    coverage = "complete" if not missing_fields else "partial"
    return {
        "kind": kind,
        "kind_label": {
            "estimate": "Estimate",
            "historical": "Historical result",
            "realized": "Actual realized profit",
        }[kind],
        "verified": bool(verified) and not incomplete,
        "coverage": coverage,
        "capital_usd": round(capital, 2),
        "net_profit_usd": None if incomplete else round(net, 2),
        "net_profit_pct": None if pct is None else round(pct, 2),
        "fees_usd": None if parts["fees_usd"] is None else round(parts["fees_usd"], 2),
        "rewards_usd": None if parts["rewards_usd"] is None else round(parts["rewards_usd"], 2),
        "price_change_usd": None
        if parts["price_change_usd"] is None
        else round(parts["price_change_usd"], 2),
        "gas_usd": None if parts["gas_usd"] is None else round(parts["gas_usd"], 2),
        "swap_usd": None if parts["swap_usd"] is None else round(parts["swap_usd"], 2),
        "hedge_funding_usd": None
        if parts["hedge_funding_usd"] is None
        else round(parts["hedge_funding_usd"], 2),
        "hedge_trading_usd": None
        if parts["hedge_trading_usd"] is None
        else round(parts["hedge_trading_usd"], 2),
        "hodl_profit_usd": None if hodl is None else round(hodl, 2),
        "vs_hodl_usd": None if vs_hodl is None else round(vs_hodl, 2),
        "missing": missing_fields,
        "notes": list(notes or []),
    }


def estimate_plan_profit(
    *,
    capital_usd: float,
    daily_yield_usd: float,
    days: int,
    il_usd: float,
    reward_daily_usd: float = 0.0,
    gas_usd: float | None = None,
    swap_usd: float | None = None,
    hedge_funding_usd: float | None = None,
    hodl_profit_usd: float | None = None,
) -> dict[str, Any]:
    fees = daily_yield_usd * days
    rewards = reward_daily_usd * days
    notes = [
        "Estimate uses the current fee rate and a −10% price-shock IL scenario, not a forecast.",
        "Gas, swap, hedge funding, and hold comparison are estimates when shown.",
    ]
    missing: list[str] = []
    if gas_usd is None:
        missing.append("gas_usd")
    if swap_usd is None:
        missing.append("swap_usd")
    if hodl_profit_usd is None:
        missing.append("hodl_profit_usd")
    return profit_breakdown(
        capital_usd=capital_usd,
        fees_usd=fees,
        rewards_usd=rewards,
        price_change_usd=il_usd,
        gas_usd=gas_usd,
        swap_usd=swap_usd,
        hedge_funding_usd=hedge_funding_usd,
        hodl_usd=hodl_profit_usd,
        kind="estimate",
        verified=False,
        missing=missing,
        notes=notes,
    )
