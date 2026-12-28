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
from app.core.quote import is_concentrated_liquidity, liquidity_model
from app.core.pool_intel import build_verified_links, merge_pool_records, passes_phantom_filter
from app.core.quality import assess_quality
from app.core.validators import is_valid_pool_contract
from app.core.yield_routes import apply_route_yield, routes_are_exclusive
from app.core.risk_engine import (
    continuous_alpha_score,
    est_fee_usd_day,
    freeze_risk_tags,
    is_hidden_gem_pool,
    unverified_token_risk,
)


def _dedupe_key(p: dict[str, Any]) -> str:
    addr = str(p.get("pool_address") or "").strip()
    if addr:
        return f"{p.get('chain','')}:{addr.lower() if addr.startswith('0x') else addr}"
    token_key = ",".join(sorted(str(x).lower() for x in (p.get("token0_address"), p.get("token1_address")) if x))
    fee = p.get("fee_tier") or p.get("fee") or p.get("tick_spacing") or ""
    if token_key:
        return f"{p.get('chain','')}:{p.get('dex','')}:{token_key}:{fee}"
    return f"{p.get('chain','')}:{p.get('name','').lower()}:{p.get('dex','')}"


def _member_ids(p: dict[str, Any]) -> set[str]:
    ids = {str(x) for x in (p.get("_member_ids") or []) if x}
    source = str(p.get("source") or "")
    pool_id = str(p.get("pool_id") or p.get("pool_address") or "")
    if source and pool_id:
        ids.add(f"{source}:{pool_id}")
    return ids


def _same_source_conflict(prev: dict[str, Any], p: dict[str, Any]) -> bool:
    source = str(p.get("source") or "")
    pool_id = str(p.get("pool_id") or p.get("pool_address") or "")
    if not source or not pool_id:
        return False
    for member in _member_ids(prev):
        member_source, _, member_id = member.partition(":")
        if member_source == source and member_id and member_id != pool_id:
            return True
    return False


def _pair_fee_key(p: dict[str, Any]) -> str:
    token_key = ",".join(sorted(str(x).lower() for x in (p.get("token0_address"), p.get("token1_address")) if x))
    fee = p.get("fee_tier") or p.get("fee") or p.get("tick_spacing") or ""
    if not token_key:
        return ""
    return f"{p.get('chain','')}:{p.get('dex','')}:{token_key}:{fee}"


def _address_key_for_addressless(merged: dict[str, dict[str, Any]], p: dict[str, Any]) -> str | None:
    want = _pair_fee_key(p)
    if not want:
        return None
    matches = []
    for key, row in merged.items():
        addr = str(row.get("pool_address") or "").strip()
        if addr and _pair_fee_key(row) == want:
            matches.append(key)
    if len(matches) == 1:
        return matches[0]
    return None


def merge_pools(*pool_lists: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for plist in pool_lists:
        for p in plist:
            addr = str(p.get("pool_address") or "").strip()
            if addr:
                key = _dedupe_key(p)
                # Pull in an earlier addressless record for this same pool.
                loose = _pair_fee_key(p)
                addressed_same_pair = [
                    row_key
                    for row_key, row in merged.items()
                    if str(row.get("pool_address") or "").strip() and _pair_fee_key(row) == loose
                ]
                # Attach an addressless row only when this pair and fee match one addressed pool.
                unique = key not in addressed_same_pair or addressed_same_pair == [key]
                if loose and loose in merged and not str(merged[loose].get("pool_address") or "").strip() and unique and len(addressed_same_pair) <= 1:
                    pending = merged.pop(loose)
                    pending["pool_address"] = addr
                    if key in merged:
                        combined = merge_pool_records(merged[key], pending)
                        combined["_merge_key"] = key
                        combined["_member_ids"] = sorted(_member_ids(merged[key]) | _member_ids(pending))
                        merged[key] = combined
                    else:
                        merged[key] = pending
            else:
                key = str(p.get("_merge_key") or _dedupe_key(p))
                # An addressless pool joins the addressed pool with the same pair and fee.
                address_key = _address_key_for_addressless(merged, p)
                if address_key:
                    key = address_key
            prev = merged.get(key)
            if prev and not addr and _same_source_conflict(prev, p):
                pool_id = str(p.get("pool_id") or "")
                key = f"{key}:{pool_id}"
            if key not in merged:
                item = dict(p)
                item["_merge_key"] = key
                item["_member_ids"] = sorted(_member_ids(p))
                item["sources"] = list(p.get("sources") or [p.get("source")])
                merged[key] = item
            else:
                combined = merge_pool_records(merged[key], p)
                combined["_merge_key"] = key
                combined["_member_ids"] = sorted(_member_ids(merged[key]) | _member_ids(p))
                merged[key] = combined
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
    """Split LP fee APR from emissions. Exclusive routes are never added together."""
    ve33 = bool(p.get("is_ve33_dex")) or is_ve33_dex(
        str(p.get("dex") or ""), str(p.get("source") or ""), str(p.get("name") or "")
    )
    sources = p.get("sources") or []
    measured = (
        p.get("fee_source") in ("vfat", "defillama")
        or p.get("source") in ("vfat", "defillama")
        or "vfat" in sources
        or "defillama" in sources
    )
    llama = measured or (
        "apy_base" in p and "apy_reward" in p and p.get("source") != "geckoterminal"
    )
    volume_fee = float(p.get("fee_apr") or 0)
    if measured or (ve33 and llama):
        real = float(p.get("direct_fee_apr") if p.get("direct_fee_apr") is not None else p.get("apy_base") or 0)
        if real <= 0 and not ve33:
            real = float(p.get("fee_apr") or 0)
        reward = float(
            p.get("gauge_reward_apr")
            if p.get("gauge_reward_apr") is not None
            else p.get("apy_reward") or p.get("reward_apr") or 0
        )
        p["voter_fee_apr"] = None
        if p.get("gauge_unverified"):
            p["unverified_gauge"] = True
        else:
            p["unverified_gauge"] = bool(p.get("unverified_gauge")) and not measured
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
    p["direct_fee_apr"] = round(real, 4)
    p["gauge_reward_apr"] = round(reward, 4)
    p["real_fee_apr"] = round(real, 4)
    p["reward_apr"] = round(reward, 4)
    p["fee_apr"] = p["real_fee_apr"]
    if p.get("routes_exclusive") is None:
        p["routes_exclusive"] = routes_are_exclusive(p)
    apply_route_yield(p)
    return p


def alpha_score(p: dict[str, Any], hedge: dict[str, Any], meta: dict[str, Any]) -> float:
    return continuous_alpha_score(p, hedge, meta)


def net_apr(p: dict[str, Any], hedge: dict[str, Any], pair_type: str) -> float:
    """LP yield only: measured fee APR plus reward APR. Hedge funding is not mixed in."""
    del hedge, pair_type
    if p.get("total_real_apr") is not None:
        return float(p["total_real_apr"])
    return _effective_apr(p)


def optional_hedge_label(hedge: dict[str, Any]) -> str | None:
    if not hedge.get("hedgeable"):
        return None
    venue = hedge.get("venue") or "Perp"
    if "Lighter" in venue:
        return "Optional Hedge: Lighter 0%"
    if "Hyperliquid" in venue:
        return "Optional Hedge: HL"
    return f"Optional Hedge: {venue}"


def _measured_yield(p: dict[str, Any]) -> bool:
    src = str(p.get("fee_source") or p.get("source") or "")
    return src in ("defillama", "vfat")


def passes_clmm_truth_gate(p: dict[str, Any]) -> bool:
    chain = str(p.get("chain") or "")
    addr = p.get("pool_address")
    tvl = float(p.get("tvl_usd") or 0)
    vol = float(p.get("vol_24h_usd") or 0)
    if tvl < TVL_TRAP_MIN:
        return False
    if is_valid_pool_contract(chain, addr):
        return vol >= VOL_MIN_CLMM_USD or _measured_yield(p)
    if not _measured_yield(p):
        return False
    p["pool_address"] = None
    p["explorer_url"] = None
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
    p = assess_quality(p)
    for label in p.get("quality_labels") or []:
        if label not in risk_tags:
            risk_tags.append(label)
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
            "fee_reward_apr": round(float(p.get("fee_reward_apr") if p.get("fee_reward_apr") is not None else net), 2),
            "total_apr": round(eff, 2),
            "real_fee_apr": p.get("real_fee_apr"),
            "total_real_apr": p.get("total_real_apr"),
            "direct_fee_apr": p.get("direct_fee_apr"),
            "gauge_reward_apr": p.get("gauge_reward_apr"),
            "routes_exclusive": p.get("routes_exclusive"),
            "yield_route": p.get("yield_route"),
            "voter_fee_apr": p.get("voter_fee_apr"),
            "unverified_gauge": p.get("unverified_gauge"),
            "fee_estimated": p.get("fee_estimated"),
            "est_fee_usd_day": round(est_fee_usd_day(p), 2),
            "quality_flags": p.get("quality_flags") or [],
            "quality_labels": p.get("quality_labels") or [],
            "quality_ok": p.get("quality_ok", True),
            "prior_week_apr": p.get("prior_week_apr"),
            "apr_vs_prior_week": p.get("apr_vs_prior_week"),
            "apr_already_concentrated": bool(p.get("apr_already_concentrated")),
            "concentrated_liquidity": is_concentrated_liquidity(p),
            "liquidity_model": liquidity_model(p),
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
        skip_network_discovery=True,
    )
    ll_task = (
        _empty_defillama()
        if verify_gate
        else defillama.scan_defillama(fast=fast, max_pools=150 if fast else None)
    )
    ds_queries = (
        ["WETH USDC", "WBTC USDC", "SOL USDC"]
        if fast
        else ["WETH USDC", "WBTC ETH", "SOL USDC", "HYPE USDC", "AERO USDC", "AVAX USDC", "SUI USDC", "MON USDC"]
    )
    ds_task = dexscreener.scan_global_clmm(ds_queries, max_pools=24 if fast else 80)
    if fast:
        gt_res, ll_res, ds_extra = await asyncio.gather(gt_task, ll_task, ds_task)
        gt, gt_err = gt_res if isinstance(gt_res, tuple) else (gt_res, None)
        ll, ll_err = ll_res if isinstance(ll_res, tuple) else (ll_res, None)
        vf, vf_err = [], None
        ds_extra = ds_extra or []
    else:
        gt_res, ll_res, ds_extra = await asyncio.gather(gt_task, ll_task, ds_task)
        gt, gt_err = gt_res if isinstance(gt_res, tuple) else (gt_res, None)
        ll, ll_err = ll_res if isinstance(ll_res, tuple) else (ll_res, None)
        ds_extra = ds_extra or []
        vf, vf_err = await vfat.scan_vfat()
    pools = merge_pools(gt, ll, vf, ds_extra)
    for p in pools:
        p.setdefault("category", classify_category(p))
    if not fast:
        pools = await dexscreener.enrich_defillama_clmm(pools, limit=50)
        pools = merge_pools(pools)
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
        "vfat": {
            "count": len(vf),
            "error": vf_err,
            "detail": getattr(vfat, "last_scan_detail", lambda: {})(),
        },
        **perps.perp_source_status(),
    }
    return enriched, status


async def scan_all(chain: str | None = None) -> list[dict[str, Any]]:
    pools, _ = await scan_all_with_status()
    if chain and chain != "all":
        pools = [p for p in pools if p.get("chain") == chain]
    return pools