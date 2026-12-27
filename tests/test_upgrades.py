"""Tests for alerts, wallet import, ranges, hedge replay, rebalance, and profit labels."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.alerts import collect_alerts, ntfy_enabled, should_send
from app.core.hedge_replay import apply_short_hedge
from app.core.local_replay import realized_vol_pct, replay_daily_range
from app.core.profit import estimate_plan_profit, profit_breakdown
from app.core.ranges import suggest_ranges
from app.core.rebalance import advise_rebalance
from app.main import app
from app.privacy import redact_text
from app.wallet import parse_open_positions, tick_to_price
from app import database


def test_profit_breakdown_keeps_kinds_and_missing_fields() -> None:
    est = estimate_plan_profit(capital_usd=1000, daily_yield_usd=2, days=30, il_usd=-40)
    assert est["kind"] == "estimate"
    assert est["verified"] is False
    assert "gas_usd" in est["missing"]
    filled = estimate_plan_profit(
        capital_usd=1000,
        daily_yield_usd=2,
        days=30,
        il_usd=-40,
        gas_usd=1.0,
        swap_usd=2.0,
        hedge_funding_usd=0.5,
        hodl_profit_usd=-50,
    )
    assert filled["vs_hodl_usd"] is not None
    assert filled["gas_usd"] == 1.0
    realized = profit_breakdown(
        capital_usd=1000,
        fees_usd=25,
        rewards_usd=0,
        price_change_usd=-10,
        gas_usd=1.5,
        swap_usd=2,
        kind="realized",
        verified=True,
    )
    assert realized["kind_label"] == "Actual realized profit"
    assert realized["net_profit_usd"] == 11.5
    missing = profit_breakdown(
        capital_usd=1000,
        fees_usd=None,
        rewards_usd=0,
        price_change_usd=-10,
        gas_usd=None,
        swap_usd=None,
        kind="realized",
        verified=True,
    )
    assert missing["net_profit_usd"] is None
    assert missing["verified"] is False


def test_range_suggestions_include_percents_and_recommendation() -> None:
    prices = [100 + i * 0.4 for i in range(30)]
    out = suggest_ranges(p_now=110.0, daily_prices=prices)
    rec = out["recommended"]
    assert rec["p_lower"] < 110 < rec["p_upper"]
    assert rec["lower_pct"] < 0 < rec["upper_pct"]
    assert {s["id"] for s in out["suggestions"]} >= {"narrow", "standard", "wide"}
    assert realized_vol_pct(prices) is not None


def test_local_replay_is_labeled_estimate() -> None:
    prices = []
    for i in range(10):
        prices.append((f"2026-12-{i+1:02d}T00:00:00+00:00", 100.0 + i, 1.0))
    out = replay_daily_range(prices, p_lower=95, p_upper=120, capital_usd=1000, fee_apr=30)
    assert out["kind"] == "estimate"
    assert out["verified"] is False
    assert out["fees_usd"] > 0
    assert out["time_in_range_pct"] > 0


def test_rebalance_advice_wait_change_or_exit() -> None:
    inside = advise_rebalance(
        p_now=100, p_lower=90, p_upper=110, capital_usd=5000, fee_apr=25, chain="base",
        new_lower=95, new_upper=105,
    )
    assert inside["action"] == "wait"
    moved = advise_rebalance(
        p_now=120, p_lower=90, p_upper=110, capital_usd=5000, fee_apr=40, chain="base",
        new_lower=114, new_upper=126,
    )
    assert moved["action"] in {"change_range", "wait", "exit"}
    assert moved["explanation"]
    expensive = advise_rebalance(
        p_now=120, p_lower=90, p_upper=110, capital_usd=50, fee_apr=2, chain="eth",
        new_lower=114, new_upper=126,
    )
    assert expensive["action"] in {"wait", "exit"}


def test_hedge_replay_uses_funding_and_flags_liquidation() -> None:
    prices = [(f"2026-12-{i+1:02d}T00:00:00+00:00", 100.0 + i, 1.0) for i in range(6)]
    candles = [{"t": 1767225600000 + i * 86400000, "o": 100 + i, "h": 101 + i, "l": 99 + i, "c": 100 + i} for i in range(6)]
    funding = [{"time": 1767225600000 + i * 86400000, "rate": 0.0001} for i in range(6)]
    out = apply_short_hedge(
        prices=prices,
        candles=candles,
        funding=funding,
        p_lower=90,
        p_upper=120,
        capital_usd=1000,
        leverage=10,
        fee_rate=0.00045,
    )
    assert out["hedge_funding_usd"] is not None
    assert out["liquidation_price"] > 100
    missing = apply_short_hedge(
        prices=prices,
        candles=[],
        funding=[],
        p_lower=90,
        p_upper=120,
        capital_usd=1000,
        leverage=10,
        fee_rate=0.00045,
    )
    assert "funding_history" in missing["missing"]
    assert missing["verified"] is False


def test_wallet_parser_and_privacy() -> None:
    assert "0x[address]" in redact_text("wallet 0xd8dA6BF26964aF9D7eEd9e03E53415D37aA96045")
    price = tick_to_price(0, 18, 6)
    assert price > 0
    rows = parse_open_positions(
        {
            "farmBalances": [
                {
                    "chainId": 8453,
                    "protocol": {"name": "Uniswap"},
                    "underlying": [
                        {"address": "0x4200000000000000000000000000000000000006", "symbol": "WETH", "decimals": 18, "price": 2000},
                        {"address": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", "symbol": "USDC", "decimals": 6, "price": 1},
                    ],
                    "position": {
                        "principal": [
                            {"token": "0x4200000000000000000000000000000000000006", "amount": "1000000000000000000"},
                            {"token": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", "amount": "2000000000"},
                        ],
                        "fees": [
                            {"token": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", "amount": "1500000"},
                        ],
                    },
                    "nft": {"id": "1", "tickLow": -2000, "tickUp": 2000, "poolAddress": "0x1111111111111111111111111111111111111111"},
                }
            ]
        },
        {8453},
    )
    assert rows[0]["pair"] == "WETH/USDC"
    assert rows[0]["current_value_usd"] > 0
    assert rows[0]["realized_profit_usd"] is None
    assert rows[0]["kind"] == "snapshot"


def test_dry_alert_check_does_not_mark_sent(monkeypatch, tmp_path: Path) -> None:
    from app.alerts import evaluate_once, should_send

    monkeypatch.setattr("app.alerts.STATE_PATH", tmp_path / "alert_state.json")
    database.init_db()
    out = __import__("asyncio").run(evaluate_once(send=False))
    assert "fired" in out
    assert should_send("missing:out_of_range", 3600, now=10_000) is True


def test_alerts_dedup_and_disabled_by_default(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NTFY_ENABLED", "false")
    monkeypatch.delenv("NTFY_TOPIC", raising=False)
    assert ntfy_enabled() is False
    live = {
        "id": 7,
        "name": "ETH/USDC",
        "range_status": "OUT OF RANGE",
        "dist_to_lower_pct": 3,
        "dist_to_upper_pct": 8,
        "delta_drift_pct": 9,
        "funding_apr": -20,
        "mark_px": 80,
        "p_lower": 90,
        "p_upper": 110,
        "pair": "ETH/USDC",
        "chain": "base",
    }
    alerts = collect_alerts(live, 100000, -5)
    keys = {a["key"] for a in alerts}
    assert "7:out_of_range" in keys
    assert "7:hedge_drift" in keys
    assert "7:funding_cost" in keys
    monkeypatch.setattr("app.alerts.STATE_PATH", tmp_path / "alert_state.json")
    assert should_send("7:out_of_range", 3600, now=10_000) is True
    from app.alerts import mark_sent
    mark_sent("7:out_of_range", now=10_000)
    assert should_send("7:out_of_range", 3600, now=11_000) is False


def test_plan_wallet_and_rebalance_endpoints() -> None:
    database.init_db()
    with TestClient(app) as client:
        plan = client.post(
            "/api/plan",
            json={
                "capital_usd": 1000,
                "p_now": 100,
                "pool": {
                    "name": "ETH/USDC",
                    "chain": "base",
                    "fee_apr": 25,
                    "net_apr": 25,
                    "token0_address": "",
                    "token1_address": "",
                },
            },
        )
        assert plan.status_code == 200
        body = plan.json()
        assert body["recommended"]["p_lower"] < body["p_now"] < body["recommended"]["p_upper"]
        assert body["period_label"] == "Last 30 days"
        assert body["profit"]["period_label"] == "Last 30 days"
        assert body["scenarios"]["label"] == "Price-shock scenarios"
        assert body["profit"]["kind"] in {"historical", "estimate", "unavailable"}
        if body["profit"].get("available") is False:
            assert body["profit"]["headline"] is None
        bad = client.post("/api/wallet/import", json={"address": "not-a-wallet"})
        assert bad.status_code == 200
        assert bad.json()["ok"] is False
        assert "private" in bad.headers.get("cache-control", "")
        advice = client.post(
            "/api/rebalance/advice",
            json={"p_now": 120, "p_lower": 90, "p_upper": 110, "capital_usd": 2000, "fee_apr": 30, "chain": "base"},
        )
        assert advice.status_code == 200
        assert advice.json()["action"] in {"wait", "change_range", "exit"}
        status = client.get("/api/alerts/status")
        assert status.status_code == 200
        assert status.json()["enabled"] is False
        home = client.get("/")
        assert home.status_code == 200
        assert "recommended range" in home.text.lower() or "Show recommended range" in home.text


def test_replay_accepts_90_day_window_validation() -> None:
    with TestClient(app) as client:
        bad = client.post("/api/replay", json={"chain": "base", "pool_address": "nope", "days": 90})
        assert bad.status_code == 200
        assert bad.json()["status"] == "failed"
        old = client.post("/api/replay", json={"chain": "base", "pool_address": "nope", "days": 14})
        assert "7, 30, or 90" in (old.json().get("reason") or "")
