"""Pair price quotes with an explicit direction."""

from __future__ import annotations

from typing import Any


def _sym(pool: dict[str, Any], key: str, fallback: str) -> str:
    return str(pool.get(key) or pool.get(key.replace("_symbol", "")) or fallback).upper()


def _px(value: Any) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def pair_quote(
    pool: dict[str, Any],
    history: list[tuple[str, float, float]] | None = None,
) -> dict[str, Any]:
    """Return token1 per token0, with a readable label.

    Uniswap-style pool price is token1 per token0. USD marks are converted
    with token0_usd / token1_usd. A missing price is never replaced with 1.
    """
    t0 = _sym(pool, "token0_symbol", "TOKEN0")
    t1 = _sym(pool, "token1_symbol", "TOKEN1")
    px0 = _px(pool.get("token0_price_usd"))
    px1 = _px(pool.get("token1_price_usd"))
    source = "pool USD marks"
    if (px0 is None or px1 is None) and history:
        _, hx0, hx1 = history[-1]
        px0 = px0 or _px(hx0)
        px1 = px1 or _px(hx1)
        source = "latest daily USD marks"
    if px0 is None or px1 is None:
        return {
            "price": None,
            "label": f"{t1} per {t0}",
            "token0": t0,
            "token1": t1,
            "available": False,
            "source": None,
            "reason": "Token USD prices are missing, so the pair quote cannot be shown.",
        }
    price = px0 / px1
    return {
        "price": price,
        "label": f"{t1} per {t0}",
        "token0": t0,
        "token1": t1,
        "token0_usd": px0,
        "token1_usd": px1,
        "available": True,
        "source": source,
        "reason": None,
        "display": f"{price:.6g} {t1} per {t0}",
    }


def _protocol_blob(pool: dict[str, Any]) -> str:
    return " ".join(
        str(pool.get(key) or "")
        for key in ("dex", "project", "vfat_protocol_id", "vfat_farm_type", "replay_farm_type", "farm_type")
    ).lower()


def _is_stable_amm(pool: dict[str, Any]) -> bool:
    if pool.get("pool_type") in {"stable", "volatile"}:
        return pool["pool_type"] == "stable"
    blob = _protocol_blob(pool)
    if "stable" in blob or "samm" in blob:
        return True
    dex = str(pool.get("dex") or pool.get("project") or "").lower()
    if dex in {"aerodrome-v1", "velodrome", "velodrome-v1", "velodrome-v2", "velodrome-finance-v2"} or dex.endswith("-v1"):
        from app.config import is_stable

        t0 = str(pool.get("token0_symbol") or pool.get("token0") or "")
        t1 = str(pool.get("token1_symbol") or pool.get("token1") or "")
        return bool(t0 and t1 and is_stable(t0) and is_stable(t1))
    return False


def _is_v2_amm(pool: dict[str, Any]) -> bool:
    if pool.get("pool_type") == "volatile":
        return True
    if _is_stable_amm(pool):
        return False
    blob = _protocol_blob(pool)
    if any(tag in blob for tag in ("v3", "v4", "slipstream", "concentrated", "clmm")):
        return False
    dex = str(pool.get("dex") or pool.get("project") or "").lower()
    farm = str(pool.get("vfat_farm_type") or pool.get("replay_farm_type") or pool.get("farm_type") or "").lower()
    if any(tag in dex for tag in ("balancer", "traderjoe", "trader-joe", "lb")):
        return False
    constant_product = {
        "uniswap-v2",
        "uniswap_v2",
        "pancakeswap-v2",
        "pancakeswap_v2",
        "sushiswap",
        "sushiswap-v2",
        "aerodrome-v1",
        "velodrome",
        "velodrome-v1",
        "velodrome-v2",
        "camelot-v2",
        "camelot_v2",
        "quickswap",
        "quickswap-v2",
    }
    if dex in constant_product:
        return True
    if farm in {"v2", "volatile", "uniswap-v2"}:
        return True
    return False


def _has_concentrated_evidence(pool: dict[str, Any]) -> bool:
    if pool.get("apr_already_concentrated") or pool.get("tick_spacing"):
        return True
    farm = str(pool.get("vfat_farm_type") or pool.get("replay_farm_type") or pool.get("farm_type") or "").upper()
    return any(tag in farm for tag in ("CONCENTRATED", "SLIPSTREAM", "CLMM"))


def _named_v2_not_concentrated(pool: dict[str, Any]) -> bool:
    if _has_concentrated_evidence(pool):
        return False
    dex = str(pool.get("dex") or pool.get("project") or "").lower()
    if any(tag in dex for tag in ("v3", "v4", "slipstream")):
        return False
    return dex.endswith("-v2") or dex.endswith("_v2") or "balancer" in dex or "traderjoe" in dex or "trader-joe" in dex


def is_concentrated_liquidity(pool: dict[str, Any]) -> bool:
    if _is_v2_amm(pool) or _is_stable_amm(pool) or _named_v2_not_concentrated(pool):
        return False
    farm = str(pool.get("vfat_farm_type") or pool.get("replay_farm_type") or pool.get("farm_type") or "").upper()
    if "VAULT" in farm:
        return False
    category = str(pool.get("category") or "")
    if category and not category.startswith("CLMM"):
        return False
    if _has_concentrated_evidence(pool):
        return True
    if category.startswith("CLMM"):
        return True
    return False


def liquidity_model(pool: dict[str, Any]) -> str:
    """Return concentrated, v2, stable, or unknown."""
    if _is_stable_amm(pool):
        return "stable"
    if _is_v2_amm(pool):
        return "v2"
    if _named_v2_not_concentrated(pool):
        return "unknown"
    if is_concentrated_liquidity(pool):
        return "concentrated"
    return "unknown"


def quoted_price_band(pool: dict[str, Any], p_now: float) -> tuple[float | None, float | None]:
    """Convert the pool's quoted APR band into absolute pair prices."""
    if p_now <= 0 or pool.get("apr_band_min_pct") is None or pool.get("apr_band_max_pct") is None:
        return None, None
    lower = p_now * (1.0 + float(pool["apr_band_min_pct"]) / 100.0)
    upper = p_now * (1.0 + float(pool["apr_band_max_pct"]) / 100.0)
    if upper <= lower or lower <= 0:
        return None, None
    return lower, upper


def route_aprs(pool: dict[str, Any]) -> tuple[float, float, str]:
    """Return (fee APR, reward APR, route) without adding exclusive routes."""
    fee = float(pool.get("real_fee_apr") or pool.get("direct_fee_apr") or pool.get("fee_apr") or 0)
    reward = float(pool.get("gauge_reward_apr") or pool.get("reward_apr") or 0)
    route = str(pool.get("yield_route") or "")
    exclusive = bool(pool.get("routes_exclusive"))
    if exclusive and route == "gauge":
        return 0.0, reward, "gauge"
    if exclusive and route in {"fees", "fee"}:
        return fee, 0.0, "fees"
    if exclusive and reward > fee:
        return 0.0, reward, "gauge"
    if exclusive:
        return fee, 0.0, "fees"
    if fee > 0 and reward > 0:
        return fee, reward, "fees_and_rewards"
    if reward > 0 and fee <= 0:
        return 0.0, reward, "rewards"
    return fee, 0.0, route or "fees"
