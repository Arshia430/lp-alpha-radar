"""Independent checks for the PR audit findings."""

from __future__ import annotations

import math

from app.alerts import collect_alerts
from app.core.calculator import liquidity_ratio, scale_apr_for_range
from app.core.hedge_replay import apply_short_hedge
from app.core.plan_result import shock_scenarios
from app.core.v3_math import amount0_at_price, amount1_at_price, liquidity_from_value, volatile_units_at_price
from app.scanner import _dedupe_key
from app.wallet import _value_legs, parse_open_positions


def _raw_ratio(lo: float, hi: float, p: float) -> float:
    sp, sa, sb = math.sqrt(p), math.sqrt(lo), math.sqrt(hi)
    return (2 * sp) / (2 * sp - p / sb - sa)


def test_uncapped_apr_scale_matches_independent_ratio() -> None:
    p = 0.0040401
    qlo, qhi = p * (1 - 0.010939), p * (1 + 0.012072)
    clo, chi = p * (1 - 0.2087), p * (1 + 0.2087)
    quoted = _raw_ratio(qlo, qhi, p)
    chosen = _raw_ratio(clo, chi, p)
    assert quoted > 170
    assert abs(liquidity_ratio(qlo, qhi, p) - quoted) < 1e-9
    apr, scale, rescaled = scale_apr_for_range(
        497.55,
        p,
        clo,
        chi,
        apr_already_concentrated=True,
        quoted_lower=qlo,
        quoted_upper=qhi,
    )
    assert rescaled
    assert abs(scale - chosen / quoted) < 1e-9
    assert abs(apr - 497.55 * chosen / quoted) < 1e-6
    # Full-range 30-day fees on $1000, ignoring time out of range.
    fees = 1000 * (apr / 100.0) * 30 / 365
    assert 22.0 < fees < 24.0


def test_non_clmm_yield_is_not_concentrated() -> None:
    apr, mult, rescaled = scale_apr_for_range(
        5.88,
        1.0,
        0.99,
        1.01,
        apr_already_concentrated=False,
        concentrated_liquidity=False,
    )
    assert apr == 5.88
    assert mult == 1.0
    assert rescaled is False


def test_lighter_history_rate_is_percentage_points() -> None:
    # Live sample: rate 0.0012 and value 0.01904604 at about $1587 implies decimal 0.000012.
    decimal_rate = 0.0012 / 100.0
    assert abs(decimal_rate - 0.000012) < 1e-12
    assert abs(0.01904604 / 1587.17 - decimal_rate) < 2e-6


def test_token1_volatile_short_uses_token1_units() -> None:
    p, lo, hi = 0.004, 0.003, 0.005
    liquidity = liquidity_from_value(1000.0, p, lo, hi)
    units = volatile_units_at_price(liquidity, p, lo, hi, False)
    assert abs(units - amount1_at_price(liquidity, p, lo, hi)) < 1e-9
    assert units > 1


def test_hedge_token1_volatile_sizes_a_short() -> None:
    prices = [(f"2026-12-{i+1:02d}T00:00:00+00:00", 1.0, 200.0 + i) for i in range(5)]
    out = apply_short_hedge(
        prices=prices,
        candles=[],
        funding=[],
        p_lower=0.004,
        p_upper=0.006,
        capital_usd=1000,
        leverage=10,
        fee_rate=0.00045,
        volatile_is_token0=False,
    )
    assert out["short_units_end"] > 0
    assert out["entry_price"] == 200.0


def test_liquidated_hedge_stops_accruing() -> None:
    prices = [
        ("2026-12-01T00:00:00+00:00", 100.0, 1.0),
        ("2026-12-02T00:00:00+00:00", 120.0, 1.0),
        ("2026-12-03T00:00:00+00:00", 90.0, 1.0),
    ]
    candles = [
        {"t": 1767225600000, "h": 100.0},
        {"t": 1767312000000, "h": 130.0},
        {"t": 1767398400000, "h": 90.0},
    ]
    funding = [
        {"time": 1767225600000, "rate": 0.01},
        {"time": 1767312000000, "rate": 0.01},
        {"time": 1767398400000, "rate": 0.01},
    ]
    out = apply_short_hedge(
        prices=prices,
        candles=candles,
        funding=funding,
        p_lower=80,
        p_upper=140,
        capital_usd=1000,
        leverage=10,
        fee_rate=0.0,
    )
    assert out["liquidated"] is True
    # After liquidation the short is flat, so the later drop cannot add hedge profit.
    assert out["hedge_trading_usd"] < 0


def test_shock_uses_inventory_not_il_as_price_change() -> None:
    scenarios = shock_scenarios(
        capital_usd=1000,
        fee_apr=10,
        p_now=1.0,
        p_lower=0.8,
        p_upper=1.2,
        chain="base",
        fee_tier=0.0005,
        apr_already_concentrated=False,
        quoted_lower=None,
        quoted_upper=None,
        volatile_is_token0=True,
        quote_label="USDC per WETH",
        token0_usd=1.0,
        token1_usd=1.0,
    )
    row = scenarios["rows"][0]
    assert row["gas_usd"] is not None
    assert row["lp_profit_usd"] is not None
    # A -10% pair move is not the same number as impermanent loss versus hold.
    assert row["price_change_usd"] != row["vs_hodl_usd"]


def test_zero_distance_is_not_treated_as_missing() -> None:
    alerts = collect_alerts(
        {
            "id": 1,
            "name": "ETH/USDC",
            "range_status": "IN RANGE",
            "dist_to_lower_pct": 0.0,
            "dist_to_upper_pct": 8.0,
            "delta_drift_pct": 0,
            "funding_apr": 0,
        },
        None,
        None,
    )
    assert any(a["key"].endswith(":near_range") for a in alerts)


def test_solana_pools_dedupe_by_address() -> None:
    a = {"chain": "solana", "pool_address": "So11111111111111111111111111111111111111112", "name": "A", "dex": "orca"}
    b = {"chain": "solana", "pool_address": "So22222222222222222222222222222222222222222", "name": "A", "dex": "orca"}
    assert _dedupe_key(a) != _dedupe_key(b)


def test_empty_fee_list_is_zero_not_missing() -> None:
    total, missing = _value_legs([], [{"address": "0xabc", "decimals": 6, "price": 1, "symbol": "USDC"}])
    assert total == 0.0
    assert missing == []


def test_out_of_range_liquidity_conserves_value() -> None:
    p, lo, hi = 1.20, 0.80, 1.00
    value = 1000.0
    liquidity = liquidity_from_value(value, p, lo, hi)
    x = amount0_at_price(liquidity, p, lo, hi)
    y = amount1_at_price(liquidity, p, lo, hi)
    assert x == 0.0
    assert abs(y - value) < 1e-6
    p_below = 0.70
    liquidity_below = liquidity_from_value(value, p_below, lo, hi)
    x_below = amount0_at_price(liquidity_below, p_below, lo, hi)
    y_below = amount1_at_price(liquidity_below, p_below, lo, hi)
    assert y_below == 0.0
    assert abs(x_below * p_below - value) < 1e-6


def test_out_of_range_start_does_not_use_unscaled_apr() -> None:
    from app.core.local_replay import replay_daily_range

    p0 = 1.0
    prices = []
    # Start above the range, then spend most days inside it.
    path = [1.20, 1.10, 0.95, 0.92, 0.90, 0.91, 0.93, 0.94, 0.92, 0.90]
    for i, price in enumerate(path):
        prices.append((f"2026-12-{i+1:02d}T00:00:00+00:00", price, 1.0))
    out = replay_daily_range(
        prices,
        p_lower=0.80,
        p_upper=1.00,
        capital_usd=1000.0,
        fee_apr=497.47,
        apr_already_concentrated=True,
        band_min_pct=-4.0,
        band_max_pct=4.0,
        quote_ref_price=0.90,
    )
    assert out["time_in_range_pct"] < 100
    assert out["fee_apr_used"] < 497.47
    unscaled = 1000.0 * (497.47 / 100.0) * (out["time_in_range_pct"] / 100.0) * out["days"] / 365.0
    assert out["fees_usd"] < unscaled * 0.5
    # Independent scale: deposited liquidity versus the quoted band at the current price.
    chosen_l = liquidity_from_value(1.0, 1.20, 0.80, 1.00)
    quoted_l = liquidity_from_value(1.0, 0.90, 0.90 * 0.96, 0.90 * 1.04)
    expected_apr = 497.47 * chosen_l / quoted_l
    assert abs(out["fee_apr_used"] - expected_apr) < 1e-3


def test_out_of_range_scale_uses_deposited_liquidity() -> None:
    apr, scale, rescaled = scale_apr_for_range(
        497.47,
        1.20,
        0.80,
        1.00,
        apr_already_concentrated=True,
        quoted_lower=1.20 * 0.96,
        quoted_upper=1.20 * 1.04,
        deposit_price=1.20,
        quote_ref_price=1.20,
    )
    chosen_l = liquidity_from_value(1.0, 1.20, 0.80, 1.00)
    quoted_l = liquidity_from_value(1.0, 1.20, 1.20 * 0.96, 1.20 * 1.04)
    assert rescaled
    assert apr != 497.47
    assert abs(scale - chosen_l / quoted_l) < 1e-9
    assert abs(apr - 497.47 * chosen_l / quoted_l) < 1e-6


def test_token1_short_notional_uses_token1_usd() -> None:
    from app.core.v3_math import V3PositionInputs, compute_hedge_snapshot

    inputs = V3PositionInputs(
        lp_value_usd=1000.0 / 2000.0,
        p_now=0.0005,
        p_a=0.0004,
        p_b=0.0006,
        volatile_is_token0=False,
        volatile_usd=2000.0,
        capital_usd=1000.0,
        token0_usd=1.0,
        token1_usd=2000.0,
    )
    snap = compute_hedge_snapshot(inputs, 0.0, 10)
    assert snap.short_units > 0
    assert abs(snap.short_usd - snap.short_units * 2000.0) < 1e-6
    assert abs(snap.liquidation_price - 2000.0 * 1.1) < 1e-6 or snap.liquidation_price > 2000.0
    assert snap.short_usd > 100


def test_reversed_merge_inverts_apr_band() -> None:
    from app.core.pool_intel import merge_pool_records

    a = {
        "token0_address": "0xaaa",
        "token1_address": "0xbbb",
        "token0_verified": True,
        "token1_verified": True,
        "geckoterminal_verified": True,
        "source": "vfat",
        "fee_apr": 10,
    }
    b = {
        "token0_address": "0xbbb",
        "token1_address": "0xaaa",
        "apr_band_min_pct": -10.0,
        "apr_band_max_pct": 20.0,
        "source": "geckoterminal",
    }
    merged = merge_pool_records(a, b)
    assert merged["token0_address"] == "0xaaa"
    assert merged["apr_band_min_pct"] < 0
    assert merged["apr_band_max_pct"] > 0
    assert abs(merged["apr_band_min_pct"] - ((1 / 1.20) - 1) * 100) < 1e-6
    assert abs(merged["apr_band_max_pct"] - ((1 / 0.90) - 1) * 100) < 1e-6


def test_vault_dex_name_is_not_concentrated() -> None:
    from app.core.quote import is_concentrated_liquidity

    assert is_concentrated_liquidity({"category": "Yield & Vaults", "dex": "uniswap"}) is False
    assert is_concentrated_liquidity({"category": "CLMM / DEX", "dex": "uniswap"}) is True


def test_missing_address_keeps_fee_tiers_apart() -> None:
    from app.scanner import _dedupe_key

    a = {"chain": "base", "dex": "uniswap", "token0_address": "0x1", "token1_address": "0x2", "fee_tier": 0.0005, "name": "A 0.05%"}
    b = {"chain": "base", "dex": "uniswap", "token0_address": "0x1", "token1_address": "0x2", "fee_tier": 0.003, "name": "A 0.30%"}
    assert _dedupe_key(a) != _dedupe_key(b)


def test_v2_replay_uses_constant_product_not_hodl() -> None:
    from app.core.local_replay import replay_daily_range

    prices = [
        ("2026-12-01T00:00:00+00:00", 1.0, 1.0),
        ("2026-12-02T00:00:00+00:00", 1.0, 1.21),
        ("2026-12-03T00:00:00+00:00", 1.0, 1.44),
    ]
    out = replay_daily_range(
        prices,
        p_lower=0.5,
        p_upper=2.0,
        capital_usd=1000,
        fee_apr=5.88,
        concentrated_liquidity=False,
        liquidity_model="v2",
    )
    # Start 500/500. After token1 price 1.44, constant-product LP value is 1200, hold is 1220.
    assert abs(out["principal_end_usd"] - 1200.0) < 0.02
    assert abs(out["hodl_end_usd"] - 1220.0) < 0.02
    assert out["principal_end_usd"] != out["hodl_end_usd"]


def test_unknown_product_does_not_invent_profit() -> None:
    from app.core.local_replay import replay_daily_range

    prices = [(f"2026-12-{i+1:02d}T00:00:00+00:00", 1.0, 1.0) for i in range(4)]
    out = replay_daily_range(
        prices,
        p_lower=0.9,
        p_upper=1.1,
        capital_usd=1000,
        fee_apr=5.88,
        concentrated_liquidity=False,
        liquidity_model="unknown",
    )
    assert out["status"] == "failed"
    assert "not estimated" in out["reason"]


def test_aave_token_name_does_not_make_uniswap_pool_lending() -> None:
    from app.core.categories import CATEGORY_CLMM, classify_category

    assert classify_category({"dex": "uniswap-v3", "name": "AAVE-WETH"}) == CATEGORY_CLMM


def test_merge_keeps_same_source_pools_apart_after_cross_source_merge() -> None:
    from app.scanner import merge_pools

    llama_a = {"chain": "base", "dex": "uniswap", "token0_address": "0x1", "token1_address": "0x2", "fee_tier": 0.0005, "source": "defillama", "pool_id": "ll:a", "name": "A", "tvl_usd": 10}
    gecko = {"chain": "base", "dex": "uniswap", "token0_address": "0x1", "token1_address": "0x2", "fee_tier": 0.0005, "source": "geckoterminal", "pool_id": "g:a", "name": "A", "tvl_usd": 50, "token0_verified": True}
    llama_b = {"chain": "base", "dex": "uniswap", "token0_address": "0x1", "token1_address": "0x2", "fee_tier": 0.0005, "source": "defillama", "pool_id": "ll:b", "name": "B", "tvl_usd": 9}
    first = merge_pools([llama_a, gecko, llama_b])
    assert len(first) == 2
    second = merge_pools(first)
    assert len(second) == 2


def test_resolved_address_replaces_stale_merge_key() -> None:
    from app.scanner import merge_pools

    addressed = {
        "chain": "eth",
        "pool_address": "0xabc",
        "dex": "uniswap",
        "token0_address": "0x1",
        "token1_address": "0x2",
        "fee_tier": 0.003,
        "source": "vfat",
        "pool_id": "vfat:1",
        "name": "WETH/USDC",
    }
    resolved = {
        "chain": "eth",
        "pool_address": "0xabc",
        "dex": "uniswap",
        "token0_address": "0x1",
        "token1_address": "0x2",
        "fee_tier": 0.003,
        "source": "defillama",
        "pool_id": "ll:1",
        "name": "WETH-USDC",
        "_merge_key": "eth:uniswap:0x1,0x2:0.003",
    }
    merged = merge_pools([addressed, resolved])
    assert len(merged) == 1
    assert merged[0]["pool_address"] == "0xabc"


def test_addressed_pool_is_not_overwritten_by_addressless_row() -> None:
    from app.scanner import merge_pools

    pool_a = {"chain": "eth", "pool_address": "0xaaa", "dex": "uniswap", "token0_address": "0x1", "token1_address": "0x2", "fee_tier": 0.003, "source": "vfat", "pool_id": "a", "name": "A", "tvl_usd": 10}
    pool_b = {"chain": "eth", "pool_address": "0xbbb", "dex": "uniswap", "token0_address": "0x1", "token1_address": "0x2", "fee_tier": 0.003, "source": "vfat", "pool_id": "b", "name": "B", "tvl_usd": 9}
    loose = {"chain": "eth", "dex": "uniswap", "token0_address": "0x1", "token1_address": "0x2", "fee_tier": 0.003, "source": "defillama", "pool_id": "ll", "name": "loose", "tvl_usd": 8}
    pool_a2 = {"chain": "eth", "pool_address": "0xaaa", "dex": "uniswap", "token0_address": "0x1", "token1_address": "0x2", "fee_tier": 0.003, "source": "geckoterminal", "pool_id": "a2", "name": "A", "tvl_usd": 11}
    merged = merge_pools([pool_a, pool_b, loose, pool_a2])
    addresses = sorted(str(p.get("pool_address") or "") for p in merged if p.get("pool_address"))
    assert "0xaaa" in addresses
    assert "0xbbb" in addresses
    assert addresses.count("0xaaa") == 1


def test_balancer_v2_is_not_constant_product() -> None:
    from app.core.quote import is_concentrated_liquidity, liquidity_model

    assert liquidity_model({"dex": "balancer_v2", "category": "CLMM / DEX"}) == "unknown"
    assert liquidity_model({"dex": "traderjoe_v2", "category": "CLMM / DEX"}) == "unknown"
    assert is_concentrated_liquidity({"dex": "balancer_v2", "category": "CLMM / DEX"}) is False
    assert liquidity_model({"dex": "uniswap-v2"}) == "v2"
    assert liquidity_model({"dex": "camelot-v2", "category": "CLMM / DEX"}) == "v2"
    assert liquidity_model({"dex": "velodrome-v2", "category": "CLMM / DEX"}) == "v2"
    assert is_concentrated_liquidity({"dex": "camelot-v2", "category": "CLMM / DEX"}) is False
    assert liquidity_model({"dex": "pendle-v2", "category": "Yield & Vaults"}) == "unknown"
    assert liquidity_model({"dex": "ramses-v2", "category": "CLMM / DEX", "tick_spacing": 10}) == "concentrated"
    assert is_concentrated_liquidity({"dex": "ramses-v2", "apr_already_concentrated": True}) is True
    assert liquidity_model({"dex": "velodrome-v2", "token0": "USDC", "token1": "USDT"}) == "stable"
    assert liquidity_model({"dex": "velodrome-finance-v2", "token0": "USDC", "token1": "DAI"}) == "stable"


def test_uniswap_v2_is_not_treated_as_concentrated() -> None:
    from app.core.quote import is_concentrated_liquidity, liquidity_model

    pool = {"dex": "uniswap-v2", "category": "CLMM / DEX", "name": "WETH-USDC"}
    assert liquidity_model(pool) == "v2"
    assert is_concentrated_liquidity(pool) is False
    aero = {"dex": "aerodrome-v1", "category": "CLMM / DEX", "token0": "WETH", "token1": "USDC"}
    assert liquidity_model(aero) == "v2"
    stable = {"dex": "aerodrome-v1", "token0": "USDC", "token1": "USDT"}
    assert liquidity_model(stable) == "stable"


def test_v2_hedge_uses_constant_product_units() -> None:
    prices = [
        ("2026-12-01T00:00:00+00:00", 100.0, 1.0),
        ("2026-12-02T00:00:00+00:00", 101.0, 1.0),
        ("2026-12-03T00:00:00+00:00", 104.0, 1.0),
    ]
    out = apply_short_hedge(
        prices=prices,
        candles=[],
        funding=[],
        p_lower=50,
        p_upper=200,
        capital_usd=1000,
        leverage=10,
        fee_rate=0.0,
        volatile_is_token0=True,
        liquidity_model="v2",
    )
    # 500 USD of token0 at $100 is 5 units. After price 144, V2 inventory is 500/sqrt(144/100) wait:
    # x = sqrt(k * px1 / px0), start x=5, y=500, k=2500. At px0=144, x=sqrt(2500/144)=4.166...
    assert out["liquidated"] is False
    assert abs(out["short_units_end"] - (2500 / 104) ** 0.5) < 1e-6
    unknown = apply_short_hedge(
        prices=prices,
        candles=[],
        funding=[],
        p_lower=50,
        p_upper=200,
        capital_usd=1000,
        leverage=10,
        fee_rate=0.0,
        liquidity_model="unknown",
    )
    assert unknown["status"] == "failed"


def test_addressless_cross_source_pools_merge_but_fee_tiers_do_not() -> None:
    from app.scanner import merge_pools

    a = {"chain": "base", "dex": "uniswap", "token0_address": "0x1", "token1_address": "0x2", "fee_tier": 0.0005, "source": "defillama", "name": "WETH-USDC", "tvl_usd": 10}
    b = {"chain": "base", "dex": "uniswap", "token0_address": "0x1", "token1_address": "0x2", "fee_tier": 0.0005, "source": "geckoterminal", "name": "WETH/USDC", "pool_id": "g1", "tvl_usd": 12}
    c = {"chain": "base", "dex": "uniswap", "token0_address": "0x1", "token1_address": "0x2", "fee_tier": 0.003, "source": "defillama", "name": "WETH-USDC-30", "tvl_usd": 8}
    merged = merge_pools([a], [b, c])
    assert len(merged) == 2


def test_gauge_rebalance_does_not_add_fee_and_reward() -> None:
    from app.main import RebalanceBody, _rebalance_yield_apr

    body = RebalanceBody(
        p_now=1.0,
        p_lower=0.8,
        p_upper=0.9,
        capital_usd=1000,
        fee_apr=235.0,
        reward_apr=235.0,
        routes_exclusive=True,
        yield_route="gauge",
    )
    assert _rebalance_yield_apr(body) == 235.0


def test_empty_fees_do_not_fall_back_to_pending_rewards() -> None:
    portfolio = {
        "farmBalances": [
            {
                "chainId": 8453,
                "underlying": [
                    {"symbol": "USDC", "address": "0x1", "decimals": 6, "price": 1},
                    {"symbol": "WETH", "address": "0x2", "decimals": 18, "price": 2000},
                ],
                "position": {
                    "principal": [{"token": "0x1", "amount": "1000000"}],
                    "fees": [],
                    "rewards": [],
                },
                "pendingRewards": [{"token": "0x1", "amount": "5000000"}],
            }
        ]
    }
    rows = parse_open_positions(portfolio, {8453})
    assert rows[0]["unclaimed_fees_usd"] == 0.0
