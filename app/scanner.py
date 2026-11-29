"""Merge sources, anti-trap engine, alpha scoring (V3)."""

from __future__ import annotations

import asyncio
from typing import Any

from app.clients import defillama, dexscreener, geckoterminal, perps, vfat
from app.config import (
    ALPHA_GEM_MIN,
    ALPHA_VOL_TVL_HIGH,
    ALPHA_VOL_TVL_LOW,
    APR_SCORE_CLMM_HIGH,
    APR_SCORE_CLMM_LOW,
    APR_SCORE_LEND_HIGH,
    APR_SCORE_LEND_LOW,
    EMERGING_CHAIN_BONUS,
    FEE_APR_GEM_MIN,
    GAMMA_DRAG,
    TRAP_APR_MAX,
    TRAP_FEE_APR_MIN,
    TRAP_REWARD_APR_HIGH,
    TRAP_TX_MIN,
    TRAP_VOL_TVL_MAX,
    TVL_GEM_MAX,
    TVL_SWEET_HIGH,
    TVL_SWEET_LOW,
    TVL_TRAP_MIN,
    VOL_MIN_CLMM_USD,
    effective_apr_for_pool,
    is_decentral_stable,
    is_freeze_stable,
    is_stable,
    is_ve33_dex,
)
from app.core.categories import CATEGORY_CLMM, CATEGORY_LENDING, CATEGORY_YIELD, classify_category
from app.core.pool_intel import build_verified_links, merge_pool_records, passes_phantom_filter
from app.core.validators import is_valid_pool_contract
from app.core.risk_engine import (
    continuous_alpha_score,
    est_fee_usd_day,
    freeze_risk_tags,
    is_hidden_gem_pool,
    unverified_token_risk,
)


def _dedupe_key(p: dict[str, Any]) -> str:
    addr = (p.get("pool_address") or "").lower()
    if addr.startswith("0x"):
        return f"{p.get('chain','')}:{addr}"
    return f"{p.get('chain','')}:{p.get('name','').lower()}:{p.get('dex','')}"


def merge_pools(*pool_lists: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for plist in pool_lists:
        for p in plist:
            key = _dedupe_key(p)
            if key not in merged:
                merged[key] = dict(p)
                merged[key]["sources"] = [p.get("source")]
            else:
                merged[key] = merge_pool_records(merged[key], p)
    return list(merged.values())


def _effective_apr(p: dict[str, Any]) -> float:
    if p.get("effective_apr") is not None:
        return float(p["effective_apr"])
    return effective_apr_for_pool(p)


def trap_reasons(p: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    tvl = float(p.get("tvl_usd") or 0)
    vol = float(p.get("vol_24h_usd") or 0)
    fee_apr = float(p.get("fee_apr") or 0)
    reward_apr = float(p.get("reward_apr") or 0)
    effective = _effective_apr(p)
    ve33 = bool(p.get("is_ve33_dex")) or is_ve33_dex(
        str(p.get("dex") or ""), str(p.get("source") or ""), str(p.get("name") or "")
    )
    if p.get("outlier"):
        reasons.append("DefiLlama outlier flag")
    if p.get("wash_trade_flag"):
        reasons.append("Wash trade pattern (high tx, few unique wallets)")
    uv, uv_reasons = unverified_token_risk(
        p.get("token0_verified"),
        p.get("token1_verified"),
        str(p.get("token0_symbol") or p.get("token0") or ""),
        str(p.get("token1_symbol") or p.get("token1") or ""),
    )
    if uv:
        reasons.extend(uv_reasons)
    if tvl < TVL_TRAP_MIN:
        reasons.append(f"TVL ${tvl:,.0f} < $50k")
    if effective > TRAP_APR_MAX:
        reasons.append(f"Total APR {effective:.0f}% > 500% depeg/mirage trap")
    if tvl > 0 and vol / tvl > TRAP_VOL_TVL_MAX:
        reasons.append(f"Vol/TVL {vol/tvl:.1f}x > 12x wash/crisis")
    tx = p.get("tx_24h")
    if tx is not None and int(tx) < TRAP_TX_MIN:
        reasons.append(f"tx_24h {tx} < 120")
    if not ve33 and fee_apr < TRAP_FEE_APR_MIN and reward_apr > TRAP_REWARD_APR_HIGH:
        reasons.append("Low fee APR + high reward APR (farm trap)")
    return reasons


def classify_pair(p: dict[str, Any]) -> dict[str, Any]:
    t0 = p.get("token0_symbol") or p.get("token0") or ""
    t1 = p.get("token1_symbol") or p.get("token1") or ""
    tags: list[str] = []
    if is_freeze_stable(t0) or is_freeze_stable(t1):
        tags.append("[FREEZE RISK]")
    if is_decentral_stable(t0) or is_decentral_stable(t1):
        tags.append("[SAFE STABLE]")
    vol0 = not is_stable(t0)
    vol1 = not is_stable(t1)
    if vol0 and vol1:
        pair_type = "volatile_volatile"
    elif vol0 or vol1:
        pair_type = "volatile_stable"
    else:
        pair_type = "stable_stable"
    hedge_sym = t0 if vol0 else (t1 if vol1 else None)
    return {
        "risk_tags": tags,
        "pair_type": pair_type,
        "hedge_symbol": hedge_sym,
        "volatile_token0": vol0,
        "volatile_token1": vol1,
    }


def apply_true_yield(p: dict[str, Any]) -> dict[str, Any]:
    """Split LP fee APR from emissions. ve(3,3) swap fees accrue to voters, not LPs."""
    ve33 = bool(p.get("is_ve33_dex")) or is_ve33_dex(
        str(p.get("dex") or ""), str(p.get("source") or ""), str(p.get("name") or "")
    )
    sources = p.get("sources") or []
    llama = (
        p.get("source") == "defillama"
        or "defillama" in sources
        or bool(p.get("defillama_pool_id"))
        or ("apy_base" in p and "apy_reward" in p and p.get("source") != "geckoterminal")
    )
    volume_fee = float(p.get("fee_apr") or 0)
    if ve33 and llama:
        real = float(p.get("apy_base") or 0)
        reward = float(p.get("apy_reward") or p.get("reward_apr") or 0)
        p["voter_fee_apr"] = None
        p["unverified_gauge"] = False
    elif ve33:
        p["voter_fee_apr"] = round(volume_fee, 4)
        real = 0.0
        reward = 0.0
        p["unverified_gauge"] = True
    else:
        real = float(p.get("apy_base") if llama else p.get("fee_apr") or 0)
        reward = float(p.get("apy_reward") or p.get("reward_apr") or 0)
        p["voter_fee_apr"] = None
        p["unverified_gauge"] = False
    p["is_ve33_dex"] = ve33
    p["real_fee_apr"] = round(real, 4)
    p["reward_apr"] = round(reward, 4)
    p["total_real_apr"] = round(real + reward, 4)
    p["fee_apr"] = p["real_fee_apr"]
    return p


def alpha_score(p: dict[str, Any], hedge: dict[str, Any], meta: dict[str, Any]) -> float:
    return continuous_alpha_score(p, hedge, meta)


def net_apr(p: dict[str, Any], hedge: dict[str, Any], pair_type: str) -> float:
    effective = _effective_apr(p)
    funding = float(hedge.get("funding_apr") or 0) if hedge.get("hedgeable") else 0.0
    ratio = 1.0 if pair_type != "stable_stable" else 0.0
    drag = GAMMA_DRAG.get(pair_type, 0.09)
    net = effective + (funding * ratio) - (drag * 100)
    return net if hedge.get("hedgeable") else effective


def optional_hedge_label(hedge: dict[str, Any]) -> str | None:
    if not hedge.get("hedgeable"):
        return None
    venue = hedge.get("venue") or "Perp"
    if "Lighter" in venue:
        return "Optional Hedge: Lighter 0%"
    if "Hyperliquid" in venue:
        return "Optional Hedge: HL"
    return f"Optional Hedge: {venue}"


def passes_clmm_truth_gate(p: dict[str, Any]) -> bool:
    chain = str(p.get("chain") or "")
    addr = p.get("pool_address")
    if not is_valid_pool_contract(chain, addr):
        return False
    tvl = float(p.get("tvl_usd") or 0)
    vol = float(p.get("vol_24h_usd") or 0)
    if tvl < TVL_TRAP_MIN or vol < VOL_MIN_CLMM_USD:
        return False
    return True


def enrich_pool(p: dict[str, Any], hedge: dict[str, Any]) -> dict[str, Any]:
    category = classify_category(p)
    p["category"] = category
    if category == CATEGORY_CLMM and not passes_clmm_truth_gate(p):
        return {}
    if not passes_phantom_filter(p, category):
        return {}
    ve33 = bool(p.get("is_ve33_dex")) or is_ve33_dex(
        str(p.get("dex") or ""), str(p.get("source") or ""), str(p.get("name") or "")
    )
    p["is_ve33_dex"] = ve33
    p = apply_true_yield(p)
    eff = float(p.get("total_real_apr") or 0)
    p["effective_apr"] = round(eff, 2)
    cls = classify_pair(p)
    reasons = trap_reasons(p)
    hard = [r for r in reasons if not (r.startswith("Unverified") or r.startswith("tx_24h"))]
    trap = bool(hard)
    fr, fr_tags = freeze_risk_tags(
        str(p.get("token0_symbol") or p.get("token0") or ""),
        str(p.get("token1_symbol") or p.get("token1") or ""),
    )
    uvr, _ = unverified_token_risk(
        p.get("token0_verified"),
        p.get("token1_verified"),
        str(p.get("token0_symbol") or p.get("token0") or ""),
        str(p.get("token1_symbol") or p.get("token1") or ""),
    )
    meta = {"trap_risk": trap, "freeze_risk": fr, "unverified_token_risk": uvr}
    score = alpha_score(p, hedge, meta)
    fee_apr = float(p.get("fee_apr") or 0)
    reward_apr = float(p.get("reward_apr") or 0)
    tvl = float(p.get("tvl_usd") or 0)
    is_gem = is_hidden_gem_pool(p, trap)
    vol = float(p.get("vol_24h_usd") or 0)
    vol_tvl = vol / tvl if tvl > 0 else 0.0
    net = net_apr(p, hedge, cls["pair_type"])
    risk_tags = list(cls["risk_tags"])
    if p.get("unverified_gauge"):
        risk_tags.append("[UNVERIFIED GAUGE]")
    if uvr:
        risk_tags.append("[UNVERIFIED]")
    if p.get("wash_trade_flag"):
        risk_tags.append("[WASH?]")
    if p.get("is_new_pool"):
        risk_tags.append("[NEW POOL]")
    if ve33:
        risk_tags.append("[VE(3,3)]")
    if p.get("vfat_supported"):
        risk_tags.append("[VFAT]")
    p = build_verified_links(p)
    oh = optional_hedge_label(hedge)
    out = dict(p)
    out.update(
        {
            "risk_tags": risk_tags,
            "pair_type": cls["pair_type"],
            "hedge_symbol": cls["hedge_symbol"],
            "volatile_token0": cls["volatile_token0"],
            "trap_risk": trap,
            "trap_reasons": reasons,
            "freeze_risk": fr,
            "freeze_risk_tags": fr_tags,
            "unverified_token_risk": uvr,
            "alpha_score": round(score, 1),
            "is_hidden_gem": is_gem,
            "vol_tvl": round(vol_tvl, 2),
            "net_apr": round(net, 2),
            "hedge": hedge,
            "optional_hedge": oh,
            "direct_pool_url": p.get("direct_pool_url"),
            "fee_reward_apr": round(fee_apr + reward_apr, 2),
            "total_apr": round(eff, 2),
            "real_fee_apr": p.get("real_fee_apr"),
            "total_real_apr": p.get("total_real_apr"),
            "voter_fee_apr": p.get("voter_fee_apr"),
            "unverified_gauge": p.get("unverified_gauge"),
            "fee_estimated": p.get("fee_estimated"),
            "est_fee_usd_day": round(est_fee_usd_day(p), 2),
        }
    )
    return out


async def _empty_defillama() -> tuple[list[dict[str, Any]], None]:
    return [], None


async def scan_all_with_status(
    *,
    fast: bool = False,
    verify_gate: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    if not fast:
        await perps.refresh_perp_cache(force=True)
    gt_task = geckoterminal.scan_geckoterminal(
        volume_only=True,
        max_networks=(2 if verify_gate else 3) if fast else geckoterminal._MAX_GECKO_NETWORKS,
        skip_network_discovery=fast or verify_gate,
    )
    ll_task = (
        _empty_defillama()
        if verify_gate
        else defillama.scan_defillama(fast=fast, max_pools=150 if fast else None)
    )
    ds_boost: list[Any] = [
        dexscreener.scan_chain_clmm(
            "base",
            ["AERO", "WETH", "USDC", "cbBTC"],
            max_pools=8 if fast else 18,
        ),
        dexscreener.scan_chain_clmm(
            "hyperevm",
            ["WHYPE", "USDC", "HYPE", "UBTC"],
            max_pools=8 if fast else 18,
        ),
        dexscreener.scan_chain_clmm(
            "monad",
            ["MON", "WMON", "USDC"],
            max_pools=8 if fast else 18,
        ),
    ]
    if fast:
        gt_res, ll_res, ds_base, ds_hyper, ds_monad = await asyncio.gather(gt_task, ll_task, *ds_boost)
        gt, gt_err = gt_res if isinstance(gt_res, tuple) else (gt_res, None)
        ll, ll_err = ll_res if isinstance(ll_res, tuple) else (ll_res, None)
        vf, vf_err = [], None
        ds_extra = (ds_base or []) + (ds_hyper or []) + (ds_monad or [])
    else:
        vf_task = vfat.scan_vfat()
        gt_res, ll_res, vf_res, ds_base, ds_hyper, ds_monad = await asyncio.gather(
            gt_task, ll_task, vf_task, *ds_boost
        )
        gt, gt_err = gt_res if isinstance(gt_res, tuple) else (gt_res, None)
        ll, ll_err = ll_res if isinstance(ll_res, tuple) else (ll_res, None)
        vf, vf_err = vf_res if isinstance(vf_res, tuple) else (vf_res, None)
        ds_extra = (ds_base or []) + (ds_hyper or []) + (ds_monad or [])
    pools = merge_pools(gt, ll, vf, ds_extra)
    for p in pools:
        p.setdefault("category", classify_category(p))
    if not fast:
        pools = await dexscreener.enrich_defillama_clmm(pools, limit=30)
    if fast:
        pools = sorted(pools, key=lambda x: -float(x.get("tvl_usd") or 0))[:90]
    enriched: list[dict[str, Any]] = []
    for p in pools:
        cls = classify_pair(p)
        p["volatile_token0"] = cls["volatile_token0"]
        sym = cls.get("hedge_symbol") or p.get("token0")
        hedge = perps.hedge_quote_for_token(str(sym or ""))
        if not hedge["hedgeable"]:
            t1 = p.get("token1")
            if t1:
                hedge = perps.hedge_quote_for_token(str(t1))
        row = enrich_pool(p, hedge)
        if row:
            enriched.append(row)
    enriched.sort(key=lambda x: x.get("alpha_score", 0), reverse=True)
    status = {
        "geckoterminal": {"count": len(gt), "error": gt_err},
        "defillama": {"count": len(ll), "error": ll_err},
        "vfat": {"count": len(vf), "error": vf_err},
        **perps.perp_source_status(),
    }
    return enriched, status


async def scan_all(chain: str | None = None) -> list[dict[str, Any]]:
    pools, _ = await scan_all_with_status()
    if chain and chain != "all":
        pools = [p for p in pools if p.get("chain") == chain]
    return pools