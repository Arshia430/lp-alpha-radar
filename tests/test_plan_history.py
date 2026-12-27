"""Default plan profit is a 30-day historical comparison, not a -10% shock."""

from __future__ import annotations

from app.core.plan_result import historical_profit_card, shock_scenarios
from app.core.quote import pair_quote, route_aprs


def test_usdc_mrnac_quote_is_not_token0_usd() -> None:
    quote = pair_quote(
        {
            "token0_symbol": "USDC",
            "token1_symbol": "MRNAC",
            "token0_price_usd": 1.0,
            "token1_price_usd": 0.25,
        }
    )
    assert quote["available"] is True
    assert quote["label"] == "MRNAC per USDC"
    assert abs(quote["price"] - 4.0) < 1e-9
    missing = pair_quote({"token0_symbol": "USDC", "token1_symbol": "MRNAC"})
    assert missing["available"] is False
    assert missing["price"] is None


def test_exclusive_route_does_not_add_fees_and_rewards() -> None:
    fee, reward, route = route_aprs(
        {
            "routes_exclusive": True,
            "yield_route": "fees",
            "real_fee_apr": 40,
            "reward_apr": 80,
        }
    )
    assert route == "fees"
    assert fee == 40
    assert reward == 0


def test_historical_card_compares_same_window_and_does_not_double_count() -> None:
    card = historical_profit_card(
        {
            "source": "vfat",
            "kind": "historical",
            "status": "verified",
            "verified": True,
            "pnl_usd": 30,
            "fees_usd": 20,
            "rewards_usd": 0,
            "price_change_usd": 10,
            "ending_value_usd": 1030,
            "hodl_end_usd": 980,
        },
        capital_usd=1000,
        days=30,
    )
    assert card["period_label"] == "Last 30 days"
    assert card["net_profit_usd"] == 30
    assert card["hodl_profit_usd"] == -20
    assert card["vs_hodl_usd"] == 50
    assert card["fees_usd"] + card["rewards_usd"] + card["price_change_usd"] == 30
    assert card["verified"] is True
    unverified = historical_profit_card(
        {
            "source": "daily_prices",
            "kind": "estimate",
            "status": "unverified",
            "verified": False,
            "pnl_usd": 12,
            "fees_usd": 8,
            "emissions_usd": 0,
            "price_change_usd": 4,
            "ending_value_usd": 1012,
            "hodl_end_usd": 1005,
            "reason": "Daily USD marks",
        },
        capital_usd=1000,
    )
    assert unverified["verified"] is False
    assert unverified["period_label"] == "Last 30 days"
    assert "not actual profit" in unverified["headline_note"]
    assert "Last 30 days" not in unverified["headline_note"]
    missing = historical_profit_card(None, capital_usd=1000)
    assert missing["available"] is False
    assert missing["headline"] is None


def test_shock_scenarios_are_separate_from_history() -> None:
    out = shock_scenarios(
        capital_usd=1000,
        fee_apr=20,
        p_now=100,
        p_lower=80,
        p_upper=120,
        chain="base",
        fee_tier=0.003,
        apr_already_concentrated=True,
        quoted_lower=None,
        quoted_upper=None,
    )
    assert out["label"] == "Price-shock scenarios"
    assert any(row["id"] == "m10" for row in out["rows"])
    assert "not the last 30 days" in out["note"]
