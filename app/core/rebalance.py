"""Advice for an LP that has left its price range."""

from __future__ import annotations

from typing import Any

from app.core.calculator import simulate_range
from app.core.v3_math import range_status


# Conservative public-chain cost assumptions. These are estimates, not quotes.
_GAS_USD = {
    "eth": 18.0,
    "ethereum": 18.0,
    "base": 0.35,
    "arbitrum": 0.45,
    "optimism": 0.40,
    "bsc": 0.25,
    "avax": 0.40,
    "hyperevm": 0.20,
    "polygon": 0.10,
    "sonic": 0.10,
    "monad": 0.20,
    "mantle": 0.10,
    "celo": 0.10,
    "robinhood": 0.35,
    "arc": 0.20,
    "ink": 0.25,
    "unichain": 0.25,
    "plasma": 0.20,
    "worldchain": 0.25,
    "katana": 0.25,
    "berachain": 0.20,
    "elysium": 0.20,
}
_SWAP_BPS = 8.0  # 0.08% pool fee plus a small buffer, applied to the out-of-range inventory


def gas_usd_for(chain: str) -> float:
    return _GAS_USD.get((chain or "").lower(), 1.0)


def estimate_round_trip_cost(chain: str, capital_usd: float, fee_tier: float | None = None) -> dict[str, Any]:
    """Entry and exit cost for a new LP, charged once each."""
    gas = gas_usd_for(chain)
    swap_rate = (fee_tier if fee_tier and fee_tier > 0 else _SWAP_BPS / 10_000.0) + 0.0005
    # A USD deposit usually swaps about half into the other token, then swaps back on exit.
    swap = capital_usd * 0.5 * swap_rate * 2.0
    return {
        "gas_usd": round(gas * 2.0, 2),
        "swap_usd": round(swap, 2),
        "total_usd": round(gas * 2.0 + swap, 2),
        "kind": "estimate",
        "note": "Entry and exit gas and swap costs are estimates, charged once, not live quotes.",
    }


def estimate_move_cost(chain: str, capital_usd: float, fee_tier: float | None = None) -> dict[str, Any]:
    gas = gas_usd_for(chain)
    swap_rate = (fee_tier if fee_tier and fee_tier > 0 else _SWAP_BPS / 10_000.0) + 0.0005
    # Out of range the position is one-sided, so a move typically swaps about half the capital.
    swap = capital_usd * 0.5 * swap_rate
    return {
        "gas_usd": round(gas * 2.0, 2),  # withdraw + redeposit
        "swap_usd": round(swap, 2),
        "total_usd": round(gas * 2.0 + swap, 2),
        "kind": "estimate",
        "note": "Move cost is an estimate from typical chain gas and a one-sided swap, not a live quote.",
    }


def advise_rebalance(
    *,
    p_now: float,
    p_lower: float,
    p_upper: float,
    capital_usd: float,
    fee_apr: float,
    chain: str,
    new_lower: float,
    new_upper: float,
    fee_tier: float | None = None,
    apr_already_concentrated: bool = True,
    days_horizon: int = 14,
    quoted_lower: float | None = None,
    quoted_upper: float | None = None,
    concentrated_liquidity: bool = True,
) -> dict[str, Any]:
    status = range_status(p_now, p_lower, p_upper)
    cost = estimate_move_cost(chain, capital_usd, fee_tier)
    new_sim = simulate_range(
        capital_usd,
        fee_apr,
        p_now,
        new_lower,
        new_upper,
        apr_already_concentrated=apr_already_concentrated,
        quoted_lower=quoted_lower,
        quoted_upper=quoted_upper,
        concentrated_liquidity=concentrated_liquidity,
    )
    expected_income = float(new_sim["daily_yield_usd"]) * days_horizon
    stay_income = 0.0 if status == "OUT OF RANGE" else float(
        simulate_range(
            capital_usd,
            fee_apr,
            p_now,
            p_lower,
            p_upper,
            apr_already_concentrated=apr_already_concentrated,
            quoted_lower=quoted_lower,
            quoted_upper=quoted_upper,
            concentrated_liquidity=concentrated_liquidity,
        )["daily_yield_usd"]
    ) * days_horizon
    reasons: list[str] = []
    if status != "OUT OF RANGE":
        action = "wait"
        reasons.append("Price is still inside the current range, so a move would spend gas without restoring fee income.")
        if status.startswith("NEAR"):
            reasons.append("Price is close to a bound. Watch the next move before paying to reset.")
    elif cost["total_usd"] >= expected_income:
        action = "exit" if expected_income < cost["total_usd"] * 0.5 else "wait"
        if action == "wait":
            reasons.append(
                f"Moving now costs about ${cost['total_usd']:.2f}, which is more than the estimated "
                f"${expected_income:.2f} the new range could earn in {days_horizon} days."
            )
            reasons.append("Waiting is cheaper unless you need the capital elsewhere.")
        else:
            reasons.append(
                f"The new range is only expected to earn about ${expected_income:.2f} in {days_horizon} days, "
                f"while moving costs about ${cost['total_usd']:.2f}."
            )
            reasons.append("Exiting avoids paying more to reset than the range is likely to earn soon.")
    else:
        action = "change_range"
        reasons.append(
            f"The position is out of range, so fee income is paused. A new range around the current price "
            f"could earn about ${expected_income:.2f} in {days_horizon} days versus a move cost of "
            f"${cost['total_usd']:.2f}."
        )
        reasons.append("This compares estimated income with estimated costs. It does not place a transaction.")
    labels = {
        "wait": "Wait",
        "change_range": "Change the range",
        "exit": "Exit",
    }
    return {
        "action": action,
        "action_label": labels[action],
        "range_status": status,
        "p_now": p_now,
        "current_range": {"lower": p_lower, "upper": p_upper},
        "suggested_range": {"lower": new_lower, "upper": new_upper},
        "move_cost": cost,
        "expected_income_usd": round(expected_income, 2),
        "stay_income_usd": round(stay_income, 2),
        "horizon_days": days_horizon,
        "explanation": " ".join(reasons),
        "reasons": reasons,
        "kind": "estimate",
        "verified": False,
    }
