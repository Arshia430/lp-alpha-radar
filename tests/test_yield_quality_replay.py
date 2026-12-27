"""Regression tests for exclusive yields, VFAT bands, quality flags, and replay."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.clients.vfat import _farm_record, merge_farm_routes, opportunity_record
from app.core.calculator import concentrated_il_pct, il_pct, simulate_range
from app.core.pool_intel import merge_pool_records
from app.core.price_band import convert_vfat_band, tick_offset_to_price_pct
from app.core.quality import assess_quality
from app.core.replay import classify_replay, max_drawdown_pct
from app.core.yield_routes import apply_route_yield
from app.main import app
from app.scanner import apply_true_yield, enrich_pool


AERO_ITEM = {
    "chainId": 8453,
    "firstSeenAt": "2026-01-01T00:00:00.000Z",
    "displayOptionId": "lp",
    "pool": {
        "address": "0x294666ad6a415e8c33af801225c04079bb4f1133",
        "symbol": "UNI-V3",
        "tickSpacing": 10,
        "currentFee": 500,
        "totalLiquidity": 273772.0,
        "volumeUsd7d": 5_381_073.0,
        "underlying": [
            {"symbol": "USDC", "address": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"},
            {"symbol": "CRCLC", "address": "0xb20000000000000000000019f6e7c675b73c2e4d"},
        ],
    },
    "options": [
        {
            "id": "lp",
            "kind": "lp",
            "type": "UNISWAP_V3",
            "isKilled": False,
            "avgApr": 401.16,
            "activeLiquidity": 84243.0,
            "protocol": {"id": "aero", "name": "Aero", "url": "https://aero.xyz"},
            "feeIncomeSources": {"weekly": "recorded"},
            "aprBasis": {"components": [{"kind": "swapFees", "aprPercent": 401.16}]},
            "guaranteedAprPricePercentRange": {
                "minPricePercent": -1.1,
                "maxPricePercent": 1.3,
                "widthPercent": 2.4289,
                "rangePercentageConvention": "price",
            },
            "yieldTrends": {
                "asOf": datetime.now(timezone.utc).isoformat(),
                "baselines": {"7": {"avgApr": 180.0, "observedAt": "2026-12-19T23:00:00.000Z"}},
            },
        },
        {
            "id": "stake",
            "kind": "lp-stake",
            "type": "AERO_CL_GAUGE",
            "isKilled": False,
            "avgApr": 431.62,
            "activeLiquidity": 64916.0,
            "protocol": {"id": "aero", "name": "Aero"},
            "aprBasis": {"components": [{"kind": "staking", "aprPercent": 431.62}]},
            "weeklyRewards": [
                {
                    "type": "onchain",
                    "amountUsd": 535.7,
                    "token": {"valuation": {"status": "supported"}},
                }
            ],
            "guaranteedAprPricePercentRange": {
                "minPricePercent": -0.9,
                "maxPricePercent": 1.0,
                "widthPercent": 1.918,
                "rangePercentageConvention": "price",
            },
            "yieldTrends": {
                "asOf": datetime.now(timezone.utc).isoformat(),
                "baselines": {"7": {"avgApr": 200.0}},
            },
        },
    ],
}


def test_tick_offsets_convert_to_price_percents() -> None:
    assert math.isclose(tick_offset_to_price_pct(-1.1), -1.0939, rel_tol=1e-3)
    wide = convert_vfat_band(
        {
            "minPricePercent": -575.05,
            "maxPricePercent": 575.07,
            "widthPercent": 9877648.55,
            "rangePercentageConvention": "price",
        }
    )
    assert wide["apr_band_min_pct"] < -99
    assert wide["apr_band_max_pct"] > 1000
    assert wide["apr_band_reconciled"] is True
    tight = convert_vfat_band(
        {
            "minPricePercent": -1.1,
            "maxPricePercent": 1.3,
            "widthPercent": 2.4289088824911835,
            "rangePercentageConvention": "price",
        }
    )
    assert tight["apr_band_reconciled"] is True
    assert abs(tight["apr_band_width_pct"] - 2.43) < 0.05


def test_opportunity_keeps_fee_and_gauge_separate() -> None:
    rec = opportunity_record(AERO_ITEM)
    assert rec is not None
    assert rec["direct_fee_apr"] == 401.16
    assert rec["gauge_reward_apr"] == 431.62
    assert rec["routes_exclusive"] is True
    assert rec["total_real_apr"] == 431.62
    assert rec["yield_route"] == "gauge"
    assert rec["additive_fee_reward_apr"] > 800
    assert rec["chain"] == "base"
    assert rec["token0_address"].startswith("0x")


def test_farm_merge_does_not_sum_exclusive_routes() -> None:
    lp = _farm_record(
        {
            "chainId": 8453,
            "address": "0x294666ad6a415e8c33af801225c04079bb4f1133",
            "depositOptionKind": "lp",
            "type": "UNISWAP_V3",
            "protocol": {"id": "aero", "name": "Aero"},
            "pool": {
                "address": "0x294666ad6a415e8c33af801225c04079bb4f1133",
                "underlying": [{"symbol": "USDC"}, {"symbol": "CRCLC"}],
            },
            "snapshot": {"lpApr": 401.16, "stakingApr": 0, "apr": 401.16, "poolLiquidity": 273772},
        }
    )
    gauge = _farm_record(
        {
            "chainId": 8453,
            "address": "0x6be1473ef33673673a94ae83ae9e17ce624121bc",
            "depositOptionKind": "lp-stake",
            "type": "AERO_CL_GAUGE",
            "protocol": {"id": "aero", "name": "Aero"},
            "pool": {
                "address": "0x294666ad6a415e8c33af801225c04079bb4f1133",
                "underlying": [{"symbol": "USDC"}, {"symbol": "CRCLC"}],
            },
            "snapshot": {"lpApr": 0, "stakingApr": 431.62, "apr": 431.62, "poolLiquidity": 273772},
        }
    )
    assert lp and gauge
    merged = merge_farm_routes([lp, gauge])
    assert len(merged) == 1
    row = merged[0]
    assert row["direct_fee_apr"] == 401.16
    assert row["gauge_reward_apr"] == 431.62
    assert row["total_real_apr"] == 431.62
    assert row["total_real_apr"] < 500


def test_gecko_fee_estimate_not_added_to_vfat_gauge() -> None:
    vfat = {
        "source": "vfat",
        "fee_source": "vfat",
        "chain": "hyperevm",
        "pool_address": "0x5a177cf0effb7e0e7115d792e587c1a5a9cbc9d4",
        "fee_apr": 0.0,
        "direct_fee_apr": 0.0,
        "reward_apr": 126.0,
        "gauge_reward_apr": 126.0,
        "gauge_only": True,
        "routes_exclusive": True,
        "tvl_usd": 276612,
        "name": "WHYPE/USDC",
        "dex": "Ramses",
    }
    gecko = {
        "source": "geckoterminal",
        "fee_source": "geckoterminal",
        "chain": "hyperevm",
        "pool_address": "0x5a177cf0effb7e0e7115d792e587c1a5a9cbc9d4",
        "fee_apr": 80.0,
        "reward_apr": 0.0,
        "tvl_usd": 270000,
        "vol_24h_usd": 90_000,
        "name": "WHYPE/USDC",
        "dex": "ramses",
        "fee_estimated": False,
    }
    merged = merge_pool_records(vfat, gecko)
    yielded = apply_true_yield(merged)
    assert yielded["real_fee_apr"] == 0.0
    assert yielded["reward_apr"] == 126.0
    assert yielded["total_real_apr"] == 126.0


def test_apply_route_yield_additive_when_not_exclusive() -> None:
    pool = apply_route_yield(
        {
            "fee_apr": 22.0,
            "reward_apr": 40.0,
            "apy_base": 22.0,
            "apy_reward": 40.0,
            "routes_exclusive": False,
            "source": "vfat",
        }
    )
    assert pool["total_real_apr"] == 62.0
    assert pool["yield_route"] == "fees_and_rewards"


def test_concentrated_il_exceeds_full_range_inside_band() -> None:
    full = il_pct(0.9)
    conc = concentrated_il_pct(100.0, 90.0, 95.0, 105.0)
    assert conc < full < 0
    sim = simulate_range(10_000, 50.0, 100.0, 95.0, 105.0)
    assert sim["il_model"] == "concentrated"
    assert sim["il_m10_pct"] < sim["il_m10_full_range_pct"]


def test_quality_flags_spike_stale_thin_and_estimated() -> None:
    now = datetime.now(timezone.utc)
    pool = assess_quality(
        {
            "total_real_apr": 300.0,
            "prior_week_apr": 80.0,
            "yield_as_of": (now - timedelta(hours=5)).isoformat(),
            "tvl_usd": 60_000,
            "fee_estimated": True,
            "pool_age_days": 3,
            "is_new_pool": True,
        },
        now=now,
    )
    assert "apr_spike" in pool["quality_flags"]
    assert "stale" in pool["quality_flags"]
    assert "thin_liquidity" in pool["quality_flags"]
    assert "estimated_fees" in pool["quality_flags"]
    assert "new_pool" in pool["quality_flags"]
    assert pool["quality_ok"] is False


def test_quality_filter_is_optional_in_payload() -> None:
    hedge = {"hedgeable": False, "funding_apr": 0}
    row = enrich_pool(
        {
            "dex": "uniswap-v3",
            "name": "ETH/USDC",
            "chain": "base",
            "tvl_usd": 200_000,
            "vol_24h_usd": 250_000,
            "fee_apr": 30,
            "real_fee_apr": 30,
            "reward_apr": 0,
            "tx_24h": 200,
            "token0_verified": True,
            "token1_verified": True,
            "token0_symbol": "ETH",
            "token1_symbol": "USDC",
            "wash_trade_flag": False,
            "outlier": False,
            "pool_address": "0x1234567890123456789012345678901234567890",
            "source": "geckoterminal",
            "fee_estimated": True,
        },
        hedge,
    )
    assert row
    assert "estimated_fees" in row["quality_flags"]
    assert row["quality_ok"] is False


def test_replay_marks_per_swap_unverified() -> None:
    payload = {
        "status": "done",
        "strategy": {
            "endingValueUsd": 1016.5,
            "totalPnlUsd": 16.5,
            "hodlEndUsd": 1004.0,
            "pnlVsHodlUsd": 12.5,
            "feesUsd": 12.6,
            "timeInRangePct": 100,
        },
        "coverage": {
            "feeAttribution": {"method": "per_swap", "reason": "liquidity below zero"},
            "gaps": [],
        },
        "unavailable": [],
        "assumptions": {"protocolFeeKnown": True},
    }
    out = classify_replay(payload)
    assert out["status"] == "unverified"
    assert out["verified"] is False
    assert "per_swap" in (out["reason"] or "")


def test_replay_verified_when_swap_steps_reconcile() -> None:
    payload = {
        "status": "done",
        "strategy": {
            "endingValueUsd": 1016.547,
            "totalPnlUsd": 16.547,
            "hodlEndUsd": 1004.038,
            "pnlVsHodlUsd": 12.509,
            "feesUsd": 12.647,
            "timeInRangePct": 100,
        },
        "coverage": {
            "feeAttribution": {"method": "swap_steps", "verification": "agg98_fee_growth"},
            "gaps": [],
        },
        "unavailable": [],
        "assumptions": {"protocolFeeKnown": True},
    }
    out = classify_replay(payload)
    assert out["status"] == "verified"
    assert out["verified"] is True


def test_drawdown_from_principal_series() -> None:
    dd = max_drawdown_pct([("a", 1000.0), ("b", 1100.0), ("c", 880.0)])
    assert dd is not None
    assert math.isclose(dd, 20.0, rel_tol=1e-6)


def test_simulate_and_replay_endpoints_exist() -> None:
    with TestClient(app) as client:
        sim = client.post(
            "/api/calculator/simulate",
            json={
                "capital_usd": 5000,
                "apr": 40,
                "p_now": 100,
                "p_lower": 95,
                "p_upper": 105,
            },
        )
        assert sim.status_code == 200
        body = sim.json()
        assert body["daily_yield_usd"] > 0
        bad = client.post("/api/replay", json={"chain": "base", "pool_address": "nope", "days": 7})
        assert bad.status_code == 200
        assert bad.json()["status"] == "failed"
