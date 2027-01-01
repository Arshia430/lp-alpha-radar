import asyncio

from app.cache import SCAN_CACHE
from app.core.wide import concentration
from app.wallet import _fee_tier, _fill_fee_estimates, _monthly_fee_summary, parse_open_positions

POOL = "0x" + "a" * 40


def _row(**over):
    row = {
        "chain": "base",
        "pool_address": POOL,
        "principal_usd": 1200.0,
        "staked": False,
        "tick": 0,
        "tick_low": -2000,
        "tick_high": 2000,
        "full_range": False,
    }
    row.update(over)
    return row


def _pool(**over):
    pool = {
        "chain": "base",
        "pool_address": POOL,
        "direct_fee_apr": 24.0,
        "fee_prior_week_apr": 12.0,
        "fee_band_min_pct": -10.0,
        "fee_band_max_pct": 10.0,
        "yield_route": "gauge",
        "apr_band_min_pct": -2.0,
        "apr_band_max_pct": 2.0,
        "concentrated_liquidity": True,
    }
    pool.update(over)
    return pool


def test_monthly_fee_uses_the_lower_week_and_the_positions_own_range() -> None:
    SCAN_CACHE["pools"] = [_pool()]
    row = _row()
    summary = _monthly_fee_summary([row])
    spot_conc = concentration((1.0001**-2000 - 1) * 100, (1.0001**2000 - 1) * 100)
    expected = 1200 * (12.0 * spot_conc / concentration(-10, 10)) / 100 / 12
    assert row["fee_month_note"] == "estimate"
    assert row["monthly_fee_usd"] == round(expected, 2)
    assert summary["monthly_fee_usd"] == row["monthly_fee_usd"]
    assert summary["monthly_fee_missing"] == 0


def test_staked_and_out_of_range_positions_earn_no_fees() -> None:
    SCAN_CACHE["pools"] = [_pool()]
    staked = _row(staked=True)
    outside = _row(tick=5000)
    _monthly_fee_summary([staked, outside])
    assert staked["monthly_fee_usd"] == 0 and staked["fee_month_note"] == "staked"
    assert outside["monthly_fee_usd"] == 0 and outside["fee_month_note"] == "out_of_range"


def test_a_gauge_quote_without_its_own_fee_band_is_not_treated_as_fee_income() -> None:
    SCAN_CACHE["pools"] = [_pool(fee_band_min_pct=None, fee_band_max_pct=None, fee_prior_week_apr=None)]
    row = _row()
    summary = _monthly_fee_summary([row])
    assert row["monthly_fee_usd"] is None and row["fee_month_note"] == "unknown"
    assert summary["monthly_fee_usd"] is None and summary["monthly_fee_missing"] == 1


def test_parser_keeps_the_pool_tick_and_stake_flag() -> None:
    rows = parse_open_positions(
        {
            "farmBalances": [
                {
                    "chainId": 8453,
                    "tick": 10,
                    "address": "0x" + "b" * 40,
                    "underlying": [
                        {"address": "0x1", "symbol": "WETH", "decimals": 18, "price": 2000},
                        {"address": "0x2", "symbol": "USDC", "decimals": 6, "price": 1},
                    ],
                    "position": {
                        "pool": {"address": POOL, "kind": "address"},
                        "holding": {"staked": True},
                        "principal": [{"token": "0x2", "amount": "1000000"}],
                        "fees": [],
                    },
                    "nft": {"id": "7", "tickLow": -100, "tickUp": 100, "poolAddress": POOL},
                }
            ]
        },
        {8453},
    )
    assert rows[0]["pool_address"] == POOL
    assert rows[0]["staked"] is True
    assert rows[0]["tick"] == 10
    assert rows[0]["tick_low"] == -100 and rows[0]["tick_high"] == 100


def test_a_pool_missing_from_the_scan_uses_the_last_day_of_volume(monkeypatch) -> None:
    SCAN_CACHE["pools"] = []

    async def fake_day(chain, address):
        return 100_000.0, 1_000_000.0

    monkeypatch.setattr("app.wallet._pool_day", fake_day)
    row = _row(fee_tier=0.003, tick_low=-887272, tick_high=887272, full_range=True)
    summary = asyncio.run(_fill_fee_estimates([row]))
    # Full range: 100k * 0.3% / 1M * 365 = 10.95% a year, about 10.95 dollars a month on 1200.
    assert row["fee_month_note"] == "estimate"
    assert row["monthly_fee_usd"] == round(1200 * 10.95 / 100 / 12, 2)
    assert summary["monthly_fee_known"] == 1


def test_a_zero_fee_week_stays_zero_and_does_not_use_the_market_fallback(monkeypatch) -> None:
    from app.core.pool_intel import merge_pool_records

    kept = merge_pool_records(
        {"pool_address": POOL, "source": "geckoterminal", "geckoterminal_verified": True, "fee_prior_week_apr": 0.0},
        {"pool_address": POOL, "source": "vfat", "fee_prior_week_apr": 9.0},
    )
    assert kept["fee_prior_week_apr"] == 0.0
    copied = merge_pool_records(
        {"pool_address": POOL, "source": "geckoterminal", "geckoterminal_verified": True},
        {"pool_address": POOL, "source": "vfat", "fee_prior_week_apr": 0.0},
    )
    assert copied["fee_prior_week_apr"] == 0.0
    SCAN_CACHE["pools"] = [_pool(direct_fee_apr=24.0, fee_prior_week_apr=0.0)]

    async def fake_day(chain, address):
        return 100_000.0, 1_000_000.0

    monkeypatch.setattr("app.wallet._pool_day", fake_day)
    row = _row(fee_tier=0.003)
    asyncio.run(_fill_fee_estimates([row]))
    assert row["monthly_fee_usd"] == 0 and row["fee_month_note"] == "estimate"


def test_an_unmeasured_zero_fee_apr_can_still_use_the_market(monkeypatch) -> None:
    SCAN_CACHE["pools"] = [_pool(direct_fee_apr=0.0, fee_prior_week_apr=None)]

    async def fake_day(chain, address):
        return 100_000.0, 1_000_000.0

    monkeypatch.setattr("app.wallet._pool_day", fake_day)
    row = _row(fee_tier=0.003, tick_low=-887272, tick_high=887272, full_range=True)
    asyncio.run(_fill_fee_estimates([row]))
    assert row["fee_month_note"] == "estimate"
    assert row["monthly_fee_usd"] == round(1200 * 10.95 / 100 / 12, 2)


def test_missing_ticks_on_a_concentrated_position_stay_unknown(monkeypatch) -> None:
    SCAN_CACHE["pools"] = []

    async def fake_day(chain, address):
        return 100_000.0, 1_000_000.0

    monkeypatch.setattr("app.wallet._pool_day", fake_day)
    row = _row(fee_tier=0.003, tick=None, full_range=False)
    asyncio.run(_fill_fee_estimates([row]))
    assert row["monthly_fee_usd"] is None and row["fee_month_note"] == "unknown"


def test_missing_dexscreener_volume_does_not_become_zero(monkeypatch) -> None:
    async def fake_pair(chain, address):
        return {"volume": {}, "liquidity": {"usd": 1_000_000}}

    async def fake_gecko(url, **kwargs):
        return {"data": {"attributes": {"volume_usd": {"h24": "50000"}, "reserve_in_usd": "1000000"}}}, None

    monkeypatch.setattr("app.clients.dexscreener.fetch_pair", fake_pair)
    monkeypatch.setattr("app.clients.http_client.safe_get_json_detail", fake_gecko)
    from app.wallet import _pool_day

    assert asyncio.run(_pool_day("base", POOL)) == (50000.0, 1000000.0)


def test_unusable_curve_fee_is_dropped_and_v2_uses_the_standard_fee() -> None:
    assert _fee_tier(1_500_000, "CURVE_PLAIN") is None
    assert _fee_tier(10_000, "UNISWAP_V3") == 0.01
    assert _fee_tier(None, "UNISWAP_V2_LP") == 0.003
