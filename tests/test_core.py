"""Pytest suite for V3 math, risk, pool intel, API cache."""

from __future__ import annotations

import math
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.cache import SCAN_CACHE, cache_meta
from app.core.categories import CATEGORY_CLMM, CATEGORY_LENDING, CATEGORY_YIELD, classify_category
from app.clients.geckoterminal import _parse_gecko_identity
from app.core.pool_intel import (
    dexscreener_url,
    direct_pool_url,
    explorer_url,
    live_ratio_price,
    truncate_address,
    wash_trade_flag,
)
from app.core.validators import (
    is_defillama_uuid,
    is_valid_evm_address,
    is_valid_pool_contract,
    sanitize_pool_address,
)
from app.config import parse_fee_tier_detailed
from app.core.calculator import simulate_range
from app.core.risk_engine import max_allowed_usd
from app.scanner import apply_true_yield, alpha_score, enrich_pool
from app.core.risk_engine import unverified_token_risk
from app.core.v3_math import (
    V3PositionInputs,
    amount0_at_price,
    build_rebalance_ladder,
    compute_hedge_snapshot,
    hedge_units,
    liquidity_from_value,
    range_status,
    volatile_units_at_price,
)
from app.main import app
from app.config import (
    MAX_OPEN_POSITIONS,
    MAX_PORTFOLIO_HEAT,
    MAX_RISK_PER_TRADE,
)
from app.core.risk_engine import PortfolioState, TradeProposal, evaluate_go_no_go
from app.positions_live import enrich_position
from app import database
from app.database import PositionRow
from app.scanner import enrich_pool, trap_reasons


@pytest.fixture
def v3_inputs() -> V3PositionInputs:
    return V3PositionInputs(
        lp_value_usd=10_000.0,
        p_now=3000.0,
        p_a=2500.0,
        p_b=3500.0,
        volatile_is_token0=True,
        mode="volatile_stable",
        exempt_token="none",
    )


def test_liquidity_positive(v3_inputs: V3PositionInputs) -> None:
    L = liquidity_from_value(
        v3_inputs.lp_value_usd, v3_inputs.p_now, v3_inputs.p_a, v3_inputs.p_b
    )
    assert L > 0


def test_amount0_in_range(v3_inputs: V3PositionInputs) -> None:
    L = liquidity_from_value(
        v3_inputs.lp_value_usd, v3_inputs.p_now, v3_inputs.p_a, v3_inputs.p_b
    )
    x_mid = amount0_at_price(L, 3000.0, 2500.0, 3500.0)
    x_high = amount0_at_price(L, 3500.0, 2500.0, 3500.0)
    assert x_mid > 0
    assert x_high == 0.0


def test_volatile_volatile_exempt_token0() -> None:
    assert hedge_units(1.5, "volatile_volatile", "token0", True) == 0.0
    assert hedge_units(1.5, "volatile_volatile", "token1", True) == 1.5


def test_emergency_reduce_only_at_pb(v3_inputs: V3PositionInputs) -> None:
    ladder = build_rebalance_ladder(v3_inputs, steps=9)
    assert ladder[-1].highlight and "EMERGENCY" in ladder[-1].action


def test_explorer_and_dexscreener_urls() -> None:
    addr = "0x1234567890123456789012345678901234567890"
    assert explorer_url("base", addr) == f"https://basescan.org/address/{addr}"
    assert dexscreener_url("avax", addr) == f"https://dexscreener.com/avalanche/{addr}"
    assert truncate_address(addr) == "0x1234...7890"


def test_contract_validators_reject_uuid() -> None:
    uid = "747c1d2a-1111-2222-3333-444444444444"
    assert is_defillama_uuid(uid)
    assert not is_valid_pool_contract("base", uid)
    assert sanitize_pool_address("base", uid) is None
    assert is_valid_evm_address(addr := "0x1234567890123456789012345678901234567890")


def test_gecko_identity_parse_url() -> None:
    addr = "0x1234567890123456789012345678901234567890"
    item = {
        "id": f"base_{addr}",
        "attributes": {"address": addr},
    }
    net, pool, url = _parse_gecko_identity(item, "eth", item["attributes"])
    assert net == "base"
    assert pool == addr
    assert url == f"https://www.geckoterminal.com/base/pools/{addr}"


def test_wash_trade_and_unverified_trap() -> None:
    assert wash_trade_flag(120, 80, 5, 4) is True
    uvr, reasons = unverified_token_risk(False, True, "SCAM", "USDC")
    assert uvr and reasons
    pool = {
        "wash_trade_flag": True,
        "tvl_usd": 200_000,
        "vol_24h_usd": 50_000,
        "fee_apr": 40,
        "reward_apr": 10,
        "tx_24h": 500,
        "token0_verified": False,
        "token1_verified": True,
        "token0_symbol": "SCAM",
        "token1_symbol": "USDC",
        "outlier": False,
    }
    reasons = trap_reasons(pool)
    assert any("Wash" in r for r in reasons)
    assert any("Unverified" in r for r in reasons)


def test_ratio_priced_whype_ueth_range_and_drift() -> None:
    import asyncio
    hype_mark = 25.0
    eth_mark = 2500.0
    ratio = live_ratio_price(hype_mark, eth_mark)
    assert math.isclose(ratio, 0.01, rel_tol=1e-6)
    assert range_status(ratio, 0.008, 0.012) == "IN RANGE"
    row = {
        "lp_capital_usd": 10000,
        "p_lower": 0.008,
        "p_upper": 0.012,
        "volatile_is_token0": True,
        "mode": "volatile_volatile",
        "exempt_token": "none",
        "current_short_units": 0,
        "leverage": 10,
        "base_ticker": "HYPE",
        "quote_ticker": "ETH",
        "hedge_ticker": "HYPE",
        "entry_price": ratio,
    }

    async def fake_mark(ticker: str):
        if ticker == "HYPE":
            return {"mark_px": hype_mark, "funding_apr": 5, "venue": "test", "hedgeable": True, "ticker": "HYPE"}
        return {"mark_px": eth_mark, "funding_apr": 0, "venue": "test", "hedgeable": True, "ticker": "ETH"}

    from app.clients import perps

    perps.get_mark_funding = fake_mark  # type: ignore[method-assign]
    live = asyncio.run(enrich_position(row))
    assert live["pricing_mode"] == "ratio"
    assert math.isclose(live["mark_px"], ratio, rel_tol=1e-6)
    assert live["range_status"] == "IN RANGE"
    assert live["delta_drift_pct"] >= 0


def test_cached_scanner_and_health() -> None:
    SCAN_CACHE["pools"] = [{"alpha_score": 80, "chain": "base", "name": "X/Y"}]
    SCAN_CACHE["last_updated_utc"] = datetime.now(timezone.utc).isoformat()
    with TestClient(app) as client:
        h = client.get("/api/health")
        assert h.status_code == 200
        assert h.json()["status"] == "ok"
        s = client.get("/api/scanner/pools")
        assert s.status_code == 200
        body = s.json()
        assert "source_status" in body
        assert "cache_age_seconds" in body
        assert body["count"] >= 1


def test_direct_pool_urls() -> None:
    addr = "0x1234567890123456789012345678901234567890"
    uni = direct_pool_url(
        {
            "dex": "uniswap-v3-ethereum",
            "name": "ETH/USDC",
            "chain": "eth",
            "pool_address": addr,
        }
    )
    assert uni and "app.uniswap.org" in uni and addr in uni
    sol = "7GCihgDB8fe6KNjn2MYtkzGU933zFuYKF6fK8iH8mK8d"
    met = direct_pool_url(
        {"dex": "meteora", "chain": "solana", "pool_address": sol, "name": "SOL/USDC"}
    )
    assert met and "meteora" in met and sol in met
    aero = direct_pool_url(
        {
            "dex": "aerodrome-slipstream",
            "chain": "base",
            "pool_address": addr,
            "token0_symbol": "WETH",
            "name": "WETH/USDC",
        }
    )
    assert aero and "aerodrome.finance" in aero and addr in aero
    fb = direct_pool_url(
        {
            "dex": "unknown-dex",
            "chain": "base",
            "pool_address": addr,
            "dexscreener_url": dexscreener_url("base", addr),
        }
    )
    assert fb and "dexscreener" in fb


def test_category_classification() -> None:
    assert classify_category({"dex": "aerodrome-slipstream", "name": "A/B"}) == CATEGORY_CLMM
    assert classify_category({"dex": "pendle", "name": "PT"}) == CATEGORY_YIELD
    assert classify_category({"dex": "aave-v3", "name": "USDC"}) == CATEGORY_LENDING


def test_high_score_without_perp_hedge() -> None:
    pool = {
        "dex": "pendle",
        "name": "USDC",
        "chain": "ethereum",
        "category": CATEGORY_YIELD,
        "tvl_usd": 200_000,
        "vol_24h_usd": 400_000,
        "fee_apr": 40,
        "reward_apr": 10,
        "real_fee_apr": 40,
        "tx_24h": 80,
        "token0_verified": True,
        "token1_verified": True,
        "token0_symbol": "USDC",
        "token1_symbol": "USDT",
        "outlier": False,
        "wash_trade_flag": False,
        "source": "defillama",
        "pool_address": "0x1234567890123456789012345678901234567890",
    }
    hedge = {"hedgeable": False, "funding_apr": 0, "venue": None, "ticker": None}
    meta = {"trap_risk": False, "freeze_risk": False, "unverified_token_risk": False}
    score = alpha_score(pool, hedge, meta)
    assert 0 < score < 99.9
    tied = alpha_score({**pool, "fee_apr": 400, "real_fee_apr": 400}, hedge, meta)
    assert tied < 99.9


def test_aerodrome_slipstream_reward_not_farm_trap() -> None:
    pool = {
        "dex": "aerodrome-slipstream",
        "name": "WETH/USDC",
        "chain": "base",
        "pool_address": "0x1234567890123456789012345678901234567890",
        "fee_apr": 0.0,
        "reward_apr": 85.0,
        "apy_base": 0.0,
        "apy_reward": 85.0,
        "is_ve33_dex": True,
        "tvl_usd": 500_000,
        "vol_24h_usd": 120_000,
        "tx_24h": 800,
        "outlier": False,
        "token0_verified": True,
        "token1_verified": True,
        "token0_symbol": "WETH",
        "token1_symbol": "USDC",
        "wash_trade_flag": False,
    }
    reasons = trap_reasons(pool)
    assert not any("farm trap" in r for r in reasons)
    hedge = {"hedgeable": True, "funding_apr": 5.0, "mark_px": 3000, "venue": "Hyperliquid", "ticker": "ETH"}
    enriched = enrich_pool(pool, hedge)
    assert enriched["effective_apr"] == 85.0
    assert enriched["net_apr"] == 85.0


def test_scanner_refresh_and_put_position() -> None:
    database.init_db()
    pid = database.insert_position(
        PositionRow(
            id=None,
            name="TEST/ETH",
            pair="TEST/ETH",
            chain="base",
            dex="aerodrome",
            mode="volatile_volatile",
            exempt_token="none",
            lp_capital_usd=5000,
            p_lower=0.01,
            p_upper=0.02,
            volatile_is_token0=True,
            current_short_units=0.5,
            hedge_ticker="ETH",
            hedge_venue="HL",
            leverage=10,
            entry_price=0.015,
            portfolio_total_usd=100000,
            quote_ticker="ETH",
            base_ticker="ETH",
        )
    )
    with TestClient(app) as client:
        refresh = client.post("/api/scanner/refresh")
        assert refresh.status_code == 200
        body = refresh.json()
        assert body["status"] in ("started", "already_running")
        assert body["is_refreshing"] is True
        put = client.put(f"/api/positions/{pid}", json={"lp_capital_usd": 7500, "p_lower": 0.009})
        assert put.status_code == 200
        assert put.json()["ok"] is True


def test_go_no_go_gates() -> None:
    portfolio = PortfolioState(100_000.0, 0.02, 1, 75_000.0)
    trade = TradeProposal(10_000, 2_000, 0.03, 0, 5000, 3500, "ETH", "USDC", 5)
    assert evaluate_go_no_go(portfolio, trade).decision == "GO"
    assert evaluate_go_no_go(portfolio, TradeProposal(10_000, 2_000, MAX_RISK_PER_TRADE + 0.01, 0, 5000, 3500, "ETH", "USDC", 5)).decision == "NO-GO"
    assert evaluate_go_no_go(PortfolioState(100_000, MAX_PORTFOLIO_HEAT, 1, 75_000), trade).decision == "NO-GO"
    assert evaluate_go_no_go(PortfolioState(100_000, 0.02, MAX_OPEN_POSITIONS, 75_000), trade).decision == "NO-GO"
    assert evaluate_go_no_go(PortfolioState(100_000, 0.02, 1, 11_000), trade).decision == "NO-GO"
    assert evaluate_go_no_go(portfolio, TradeProposal(10_000, 2_000, 0.03, 0, 3500, 3500, "ETH", "USDC", 5)).decision == "NO-GO"


def test_fee_parse_and_ve33_zero_fake_lp_fee() -> None:
    dec, est = parse_fee_tier_detailed("USDC / WHYPE 0.002%")
    assert dec == 0.00002 and est is False
    unk, est2 = parse_fee_tier_detailed("mystery pool")
    assert unk == 0.0001 and est2 is True
    nest = apply_true_yield({"dex": "nest", "source": "geckoterminal", "fee_apr": 80.0, "name": "A/B"})
    assert nest["real_fee_apr"] == 0.0 and nest["unverified_gauge"] is True
    vfat_nest = apply_true_yield(
        {
            "dex": "Nest",
            "source": "vfat",
            "fee_source": "vfat",
            "fee_apr": 22.0,
            "apy_base": 22.0,
            "apy_reward": 40.0,
            "name": "WHYPE/USDC",
        }
    )
    assert vfat_nest["real_fee_apr"] == 22.0 and vfat_nest["total_real_apr"] == 62.0
    assert vfat_nest["unverified_gauge"] is False
    aero = apply_true_yield(
        {"dex": "aerodrome-slipstream", "apy_base": 0.0, "apy_reward": 40.0, "fee_apr": 90, "name": "WETH/USDC"}
    )
    assert aero["real_fee_apr"] == 0.0 and aero["reward_apr"] == 40.0 and aero["total_real_apr"] == 40.0


def test_vfat_v4_record_keeps_lp_and_reward_apr() -> None:
    from app.clients.vfat import _farm_record

    rec = _farm_record(
        {
            "chainId": 999,
            "address": "0x1111111111111111111111111111111111111111",
            "isKilled": False,
            "protocol": {"name": "Project X", "url": "https://www.prjx.com"},
            "pool": {
                "address": "0x2222222222222222222222222222222222222222",
                "symbol": "WETH/USDC",
                "fee": 3000,
                "underlying": [{"symbol": "WETH"}, {"symbol": "USDC"}],
            },
            "snapshot": {
                "lpApr": 18.5,
                "stakingApr": 42.0,
                "offChainRewardsApr": 3.0,
                "apr": 63.5,
                "poolLiquidity": 250000,
            },
            "guaranteedAprPricePercentRange": {
                "minPricePercent": -12.5,
                "maxPricePercent": 8.0,
                "widthPercent": 20.5,
            },
        }
    )
    assert rec is not None
    assert rec["apr_band_label"] != "-12.5%…+8.0%"
    assert rec["apr_band_min_pct"] < -11
    assert rec["apr_band_max_pct"] > 8
    assert rec["apr_already_concentrated"] is True
    assert rec["chain"] == "hyperevm"
    assert rec["dex"] == "Project X"
    assert rec["name"] == "WETH/USDC"
    assert rec["fee_apr"] == 18.5
    assert rec["reward_apr"] == 45.0
    assert rec["tvl_usd"] == 250000
    assert rec["vfat_url"].startswith("https://www.prjx.com")


def test_vfat_stream_parses_one_farm_at_a_time() -> None:
    from app.clients.vfat import _FarmPump

    pump = _FarmPump()
    first = pump.feed('[{"chainId":999,"address":"0xabc"}, {"chainId":')
    assert first == [{"chainId": 999, "address": "0xabc"}]
    second = pump.feed('43114}]')
    assert second == [{"chainId": 43114}]


def test_hidden_gem_and_score_cap() -> None:
    pool = {
        "dex": "uniswap-v3",
        "name": "ETH/USDC",
        "chain": "base",
        "tvl_usd": 200_000,
        "vol_24h_usd": 250_000,
        "fee_apr": 30,
        "real_fee_apr": 30,
        "reward_apr": 0,
        "total_real_apr": 30,
        "tx_24h": 200,
        "token0_verified": True,
        "token1_verified": True,
        "token0_symbol": "ETH",
        "token1_symbol": "USDC",
        "wash_trade_flag": False,
        "outlier": False,
        "pool_address": "0x1234567890123456789012345678901234567890",
        "source": "geckoterminal",
    }
    hedge = {"hedgeable": True, "funding_apr": 2.0, "venue": "Lighter", "ticker": "ETH"}
    row = enrich_pool(dict(pool), hedge)
    assert row["is_hidden_gem"] is True
    assert row["alpha_score"] < 99.9
    dust = dict(pool)
    dust.update({"tvl_usd": 60_000, "vol_24h_usd": 5_000, "real_fee_apr": 4, "fee_apr": 4, "reward_apr": 120, "total_real_apr": 124})
    big = dict(pool)
    big.update({"tvl_usd": 4_000_000, "vol_24h_usd": 2_000_000, "real_fee_apr": 22, "fee_apr": 22, "reward_apr": 4, "total_real_apr": 26})
    hedge_off = {"hedgeable": False, "funding_apr": 0}
    assert alpha_score(big, hedge_off, {"trap_risk": False}) > alpha_score(dust, hedge_off, {"trap_risk": False})


def test_calculator_endpoint_returns_simulation() -> None:
    with TestClient(app) as client:
        r = client.post(
            "/api/calculator/go-no-go",
            json={
                "pool": {"name": "ETH/USDC", "token0": "ETH", "token1": "USDC", "total_real_apr": 30},
                "lp_capital_usd": 5000,
                "p_now": 3000,
                "p_a": 2850,
                "p_b": 3150,
                "portfolio_total_usd": 100000,
                "free_cash_usd": 80000,
                "open_position_count": 0,
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert body["simulation"]["daily_yield_usd"] > 0
        assert body["simulation"]["break_even_days"] > 0
        assert body["verdict"] in ("GO", "NO-GO")


def test_clmm_il_and_risk_gate_cash() -> None:
    sim = simulate_range(10_000, 40.0, 100.0, 95.0, 105.0)
    assert sim["concentration_multiplier"] > 1
    assert sim["break_even_days"] > 0
    assert sim["il_m10_pct"] < 0
    already = simulate_range(
        10_000, 40.0, 100.0, 95.0, 105.0, apr_already_concentrated=True, quoted_lower=95.0, quoted_upper=105.0
    )
    assert already["concentrated_apr"] == 40.0
    assert already["concentration_multiplier"] == 1.0
    portfolio = PortfolioState(100_000.0, 0.02, 1, 40_000.0)
    trade = TradeProposal(10_000, 2_000, 0.03, 0, 5000, 3500, "ETH", "USDC", 5)
    assert evaluate_go_no_go(portfolio, trade).decision == "NO-GO"
    assert max_allowed_usd(PortfolioState(100_000, 0.0, 0, 80_000)) <= 15_000