"""Keep exclusive LP fee and gauge reward routes separate."""

from __future__ import annotations

from typing import Any

def _f(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def routes_are_exclusive(pool: dict[str, Any]) -> bool:
    """True when fee APR and reward APR cannot be earned by the same LP deposit."""
    if pool.get("routes_exclusive") is True:
        return True
    if pool.get("routes_exclusive") is False:
        return False
    fee = _f(pool.get("direct_fee_apr") if pool.get("direct_fee_apr") is not None else pool.get("fee_apr") or pool.get("apy_base"))
    reward = _f(
        pool.get("gauge_reward_apr")
        if pool.get("gauge_reward_apr") is not None
        else pool.get("reward_apr") or pool.get("apy_reward")
    )
    if fee <= 0 or reward <= 0:
        return bool(pool.get("gauge_only"))
    kind = str(pool.get("deposit_kind") or "")
    farm_type = str(pool.get("vfat_farm_type") or pool.get("farm_type") or "").upper()
    if pool.get("gauge_only") or "GAUGE" in farm_type:
        return True
    if kind == "lp-stake" and fee > 0 and reward > 0 and not pool.get("route_additive"):
        return True
    sources = pool.get("sources") or []
    fee_src = str(pool.get("fee_source") or pool.get("source") or "")
    # A Gecko fee estimate plus a VFAT gauge APR is the same exclusive split.
    if reward > 0 and fee_src == "geckoterminal" and ("vfat" in sources or pool.get("source") == "vfat"):
        return True
    return False


def choose_route_apr(fee_apr: float, reward_apr: float, exclusive: bool) -> tuple[float, str]:
    """Return (net APR, route label). Exclusive routes never add."""
    fee = max(0.0, fee_apr)
    reward = max(0.0, reward_apr)
    if exclusive:
        if reward > fee:
            return reward, "gauge"
        if fee > 0:
            return fee, "fees"
        if reward > 0:
            return reward, "gauge"
        return 0.0, "none"
    if fee > 0 and reward > 0:
        return fee + reward, "fees_and_rewards"
    if fee > 0:
        return fee, "fees"
    if reward > 0:
        return reward, "rewards"
    return 0.0, "none"


def apply_route_yield(pool: dict[str, Any]) -> dict[str, Any]:
    """Set displayed APR fields from exclusive or additive routes."""
    fee = _f(
        pool.get("direct_fee_apr")
        if pool.get("direct_fee_apr") is not None
        else pool.get("real_fee_apr")
        if pool.get("real_fee_apr") is not None
        else pool.get("apy_base")
        if pool.get("apy_base") is not None
        else pool.get("fee_apr")
    )
    reward = _f(
        pool.get("gauge_reward_apr")
        if pool.get("gauge_reward_apr") is not None
        else pool.get("apy_reward")
        if pool.get("apy_reward") is not None
        else pool.get("reward_apr")
    )
    exclusive = routes_are_exclusive({**pool, "direct_fee_apr": fee, "gauge_reward_apr": reward})
    net, route = choose_route_apr(fee, reward, exclusive)
    pool["direct_fee_apr"] = round(fee, 4)
    pool["gauge_reward_apr"] = round(reward, 4)
    pool["routes_exclusive"] = exclusive
    pool["yield_route"] = route
    pool["real_fee_apr"] = round(fee, 4)
    pool["reward_apr"] = round(reward, 4)
    pool["fee_apr"] = pool["real_fee_apr"]
    pool["total_real_apr"] = round(net, 4)
    pool["fee_reward_apr"] = round(net if exclusive else fee + reward, 4)
    pool["additive_fee_reward_apr"] = round(fee + reward, 4)
    return pool
