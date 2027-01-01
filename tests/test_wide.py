import asyncio
import json
import math
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.clients import vfat
from app.core import wide
from app.core.ranges import custom_range, suggest_ranges
from app.main import app
from app.scanner import merge_pools

POOL = "0x" + "a" * 40
T0 = "0x" + "1" * 40
T1 = "0x" + "2" * 40


def option(**over):
    base = {
        "id": f"8453:{POOL}:lp",
        "kind": "lp",
        "type": "UNISWAP_V3",
        "address": POOL,
        "protocol": {"id": "aero", "name": "Aero", "url": "https://app.aero.xyz/"},
        "avgApr": 80.0,
        "activeLiquidity": 400_000,
        "inRangeLiquidity": 100_000,
        "guaranteedAprPricePercentRange": {"minPricePercent": -30, "maxPricePercent": 30},
        "feeIncomeSources": {"weekly": "measured"},
        "yieldTrends": {
            "asOf": datetime.now(timezone.utc).isoformat(),
            "baselines": {"7": {"avgApr": 90.0}, "30": {"avgApr": 85.0}},
        },
        "weeklyRewards": [{"type": "swap-fee", "amountUsd": 1000}],
    }
    return {**base, **over}


def item(opt=None, *, sigma=60.0, pool_type="concentrated", status="supported", **pool_over):
    opt = opt or option()
    created = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()
    pool = {
        "address": POOL,
        "type": pool_type,
        "underlying": [
            {"address": T0, "symbol": "WETH", "decimals": 18, "price": 2000, "tags": ["bluechip"], "valuation": {"status": status}},
            {"address": T1, "symbol": "USDC", "decimals": 6, "price": 1, "tags": ["stablecoin"], "valuation": {"status": "supported"}},
        ],
        "totalLiquidity": 2_000_000,
        "createdAt": created,
        "currentFee": 500,
        "volumeUsd1d": 1_000_000,
        "volumeUsd7d": 7_000_000,
        "assetCorrelation": {"relativeRealizedVolatilityAnnualizedPercent": sigma},
        **pool_over,
    }
    return {"id": f"8453:{POOL}", "chainId": 8453, "pool": pool, "options": [opt], "displayOptionId": opt["id"]}


def test_concentration_matches_the_closed_form() -> None:
    expected = 2.0 / (2.0 - math.sqrt(0.5) - 1.0 / math.sqrt(1.5))
    assert wide.concentration(-50, 50) == pytest.approx(expected, rel=1e-6)
    assert wide.concentration(None, None) == 1.0
    assert wide.drag_pct(80, 1.0) == pytest.approx(8.0)
    assert 0 < wide.exit_probability(-50, 50, 60) < wide.exit_probability(-25, 25, 60) <= 1
    assert wide.exit_probability(None, None, 60) == 0


def test_quoted_apr_is_converted_to_the_same_width_and_uses_the_lower_week() -> None:
    row = wide.route_row(item(), option())
    assert row["safe_apr"] == 80.0
    w50 = row["widths"]["w50"]
    assert w50["apr"] == pytest.approx(80.0 * w50["conc"] / row["conc_quoted"], abs=0.1)
    assert w50["apr"] < row["apr_now"]
    assert w50["net"] == pytest.approx(w50["apr"] - w50["drag"], abs=0.15)
    assert row["tier"] == "strong" and row["flags"] == [] and row["kind"] == "major"


@pytest.mark.parametrize(
    ("made", "flag"),
    [
        (item(option(avgApr=300.0)), "spike"),
        (item(option(avgApr=30.0), sigma=10.0), "cooling"),
        (item(option(activeLiquidity=10_000)), "thin"),
        (item(status="unassessed"), "token_risk"),
        (item(option(feeIncomeSources={"weekly": "volume-estimate"})), "estimated_fees"),
        (item(createdAt=datetime.now(timezone.utc).isoformat()), "new_pool"),
    ],
)
def test_any_warning_keeps_a_profitable_pool_out_of_the_top_list(made, flag) -> None:
    row = wide.route_row(made, made["options"][0])
    assert flag in row["flags"]
    assert row["tier"] == "watch"


def test_volatility_above_income_is_a_loss() -> None:
    made = item(sigma=400.0)
    assert wide.route_row(made, made["options"][0])["tier"] == "loss"


def test_only_constant_product_pools_count_as_full_range() -> None:
    v2 = option(type="AERODROME_V2", guaranteedAprPricePercentRange=None, avgApr=30.0)
    row = wide.route_row(item(v2, pool_type="volatile"), v2)
    assert row["full_range"] is True
    assert row["widths"]["w25"] == row["widths"]["full"] and row["widths"]["w50"]["exit30"] == 0
    for kind in ("METRIC", "LIQUIDITY_BOOK"):
        bins = option(type=kind)
        assert wide.route_row(item(bins, pool_type="volatile"), bins) is None


def _row(key, pool=POOL):
    row = wide.best_route(item())
    return {**row, "id": key, "pool_address": pool}


def test_a_partial_fetch_keeps_recent_rows_but_a_complete_one_replaces_them() -> None:
    assert wide.publish([], scanned=0, complete=True) is False
    wide.publish([_row("wide:a", "0xa"), _row("wide:b", "0xb")], scanned=2, complete=True)
    wide.publish([_row("wide:a", "0xa")], scanned=1, complete=False)
    assert {r["id"] for r in wide.payload()["rows"]} == {"wide:a", "wide:b"}
    wide.publish([_row("wide:a", "0xa")], scanned=1, complete=True)
    assert [r["id"] for r in wide.payload()["rows"]] == ["wide:a"]
    assert all("_plan" not in r for r in wide.payload()["rows"])


def test_a_pool_whose_income_share_swings_within_a_day_loses_its_place() -> None:
    def publish(band):
        made = item(option(guaranteedAprPricePercentRange={"minPricePercent": -band, "maxPricePercent": band}))
        wide.publish([wide.best_route(made)], scanned=1, complete=True)
        return wide.payload()["rows"][0]

    assert publish(30)["tier"] == "strong"
    assert publish(31)["tier"] == "strong"
    swung = publish(60)
    assert swung["tier"] == "watch" and "unstable" in swung["flags"]
    assert publish(30)["tier"] == "watch"


def test_v4_pools_that_share_one_contract_stay_separate(monkeypatch) -> None:
    def v4(digit):
        made = item()
        return {**made, "id": f"{made['id']}:poolId=0x{digit * 64}"}

    page = json.dumps({"total": 2, "items": [v4("a"), v4("b")]}).encode()
    records, routes, _, _ = vfat._parse_global_page(page)
    assert {r["pool_address"] for r in records} == {"0x" + "a" * 64, "0x" + "b" * 64}
    assert {r["pool_address"] for r in routes} == {"0x" + "a" * 64, "0x" + "b" * 64}


def _serve(monkeypatch, handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def get_client():
        return client

    monkeypatch.setattr(vfat, "get_client", get_client)


def test_global_fetch_covers_all_networks_without_a_chain_filter(monkeypatch) -> None:
    seen = []

    def handler(request):
        seen.append(request.url.params)
        return httpx.Response(200, json={"total": 1, "items": [item(), "broken", {"id": "x", "pool": 5}]})

    _serve(monkeypatch, handler)
    monkeypatch.setattr("app.clients.rate_limit.cooldown_remaining", lambda url: 0)
    records, err = asyncio.run(vfat.fetch_global())
    assert err is None and len(records) == 1
    assert len(seen) == len(vfat._GLOBAL_QUERIES) and all("chainId" not in p for p in seen)
    assert wide.payload()["counts"]["strong"] == 1


def test_scan_falls_back_to_single_chains_when_the_global_fetch_fails(monkeypatch) -> None:
    _serve(monkeypatch, lambda request: httpx.Response(503))
    monkeypatch.setattr("app.clients.rate_limit.cooldown_remaining", lambda url: 0)
    asked = []

    async def fetch_chain(chain_id):
        asked.append(chain_id)
        return [{"chain": "base", "pool_address": POOL}], None, "yield-opportunities"

    async def no_sleep(_):
        return None

    monkeypatch.setattr(vfat, "_fetch_chain", fetch_chain)
    monkeypatch.setattr(vfat.asyncio, "sleep", no_sleep)
    pools, err = asyncio.run(vfat.scan_vfat())
    assert asked == list(vfat.VFAT_CHAIN_IDS) and pools
    assert "503" in err


def test_merge_joins_an_address_less_row_only_when_one_pool_matches() -> None:
    def row(source, address, tvl, pool_id):
        return {
            "chain": "base", "dex": "aero", "name": "WETH/USDC", "token0": "WETH", "token1": "USDC",
            "token0_address": T0, "token1_address": T1, "fee_tier": 0.0005,
            "source": source, "pool_address": address, "pool_id": pool_id, "tvl_usd": tvl,
        }

    loose = row("defillama", None, 5, "llama")
    assert len(merge_pools([row("vfat", "0xaaa", 10, "a")], [dict(loose)])) == 1
    two = [row("vfat", "0xaaa", 10, "a"), row("vfat", "0xbbb", 9, "b")]
    assert len(merge_pools(two, [dict(loose)])) == 3


def test_wide_endpoint_sends_nothing_when_the_data_did_not_change() -> None:
    with TestClient(app) as client:
        wide.publish([wide.best_route(item())], scanned=1, complete=True)
        first = client.get("/api/wide", headers={"Accept-Encoding": "gzip"})
        assert first.status_code == 200 and first.headers["content-encoding"] == "gzip"
        assert first.json()["rows"][0]["pair"] == "WETH/USDC"
        again = client.get("/api/wide", headers={"If-None-Match": first.headers["etag"]})
        assert again.status_code == 304 and again.content == b""
        plain = client.get("/api/wide", headers={"Accept-Encoding": "identity"})
        assert "content-encoding" not in plain.headers
        assert plain.json() == first.json()


def test_pool_list_is_short_and_one_pool_can_be_read_in_full() -> None:
    with TestClient(app) as client:
        row = client.get("/api/pools").json()["rows"][0]
        assert row["name"] == "TEST/USDC" and "pool_address" not in row
        full = client.get("/api/pool", params={"uid": row["uid"]})
        assert full.json()["pool_address"] == "0x1234567890123456789012345678901234567890"
        assert client.get("/api/pool", params={"uid": "nope"}).status_code == 404
        assert client.get("/api/pool").status_code == 404


def test_plan_follows_the_ranking_row_and_the_chosen_width(monkeypatch) -> None:
    async def history(*args, **kwargs):
        return [(f"day{i}", 2000.0 + 20 * math.sin(i), 1.0) for i in range(31)], None

    monkeypatch.setattr("app.core.ranges.load_price_history", history)
    with TestClient(app) as client:
        wide.publish([wide.best_route(item())], scanned=1, complete=True)
        uid = wide.payload()["rows"][0]["id"]

        def plan(**body):
            return client.post("/api/plan", json={"pool_uid": uid, "capital_usd": 1000, **body})

        opened = plan(range_id="open").json()
        assert opened["pool"]["apr_basis"] == "min_now_week"
        assert opened["recommended"]["id"] == "open"
        custom = plan(width_pct=40).json()["recommended"]
        assert custom["p_lower"] / custom["p_upper"] == pytest.approx(0.6 / 1.4)
        assert plan(pool_uid="wide:gone").status_code == 404
        assert plan(width_pct=100).status_code == 422


def test_open_and_full_ranges_are_offered() -> None:
    flat = [100.0 + (i % 3) for i in range(40)]
    ids = {s["id"]: s for s in suggest_ranges(p_now=100.0, daily_prices=flat)["suggestions"]}
    assert ids["open"]["p_lower"] == pytest.approx(50.0) and ids["open"]["p_upper"] == pytest.approx(150.0)
    assert "full" in ids
    only = suggest_ranges(p_now=100.0, daily_prices=flat, liquidity_model="v2")["suggestions"]
    assert [s["id"] for s in only] == ["full"]
    assert custom_range(100.0, 40)["p_lower"] == pytest.approx(60.0)


def test_pages_are_persian_and_their_assets_are_cached_for_good() -> None:
    with TestClient(app) as client:
        for path in ("/", "/airdrop"):
            html = client.get(path).text
            assert '<html lang="fa" dir="rtl">' in html and "__V__" not in html
        src = html.split('src="/static/fa.js?v=')[1].split('"')[0]
        assert "immutable" in client.get(f"/static/fa.js?v={src}").headers["cache-control"]
        assert "immutable" not in client.get("/static/fa.js?v=old").headers.get("cache-control", "")
