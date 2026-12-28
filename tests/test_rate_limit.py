"""Scan traffic stays small and 429s reuse the last good snapshot."""

from __future__ import annotations

import asyncio

from app.clients import geckoterminal, vfat
from app.clients.rate_limit import clear_cooldowns, is_cooling_down, note_rate_limit


def test_rate_limit_cooldown_blocks_host() -> None:
    clear_cooldowns()
    note_rate_limit("https://api.vfat.io/v4/yield-opportunities?chainId=56", "30")
    assert is_cooling_down("https://api.vfat.io/v4/farms?chainId=56")
    clear_cooldowns()
    assert not is_cooling_down("https://api.vfat.io/v4/farms?chainId=56")


def test_vfat_429_does_not_fall_back_to_farms(monkeypatch) -> None:
    vfat._CHAIN_CACHE.clear()
    calls = {"farms": 0}

    async def fake_opps(chain_id: int):
        return [], "HTTP 429 for https://api.vfat.io/v4/yield-opportunities"

    async def fake_farms(chain_id: int):
        calls["farms"] += 1
        return [{"name": "SHOULD-NOT-RUN"}], None

    monkeypatch.setattr(vfat, "_fetch_chain_opportunities", fake_opps)
    monkeypatch.setattr(vfat, "_fetch_chain_farms", fake_farms)
    rows, err, src = asyncio.run(vfat._fetch_chain(56))
    assert rows == []
    assert src == "none"
    assert "429" in (err or "")
    assert calls["farms"] == 0


def test_vfat_429_reuses_stale_chain_cache(monkeypatch) -> None:
    vfat._CHAIN_CACHE.clear()
    vfat._remember_chain(8453, [{"name": "WETH/USDC", "chain": "base", "pool_address": "0xabc"}])

    async def fake_opps(chain_id: int):
        return [], "HTTP 429 for https://api.vfat.io/v4/yield-opportunities"

    async def fake_farms(chain_id: int):
        raise AssertionError("farms fallback should not run after 429")

    monkeypatch.setattr(vfat, "_fetch_chain_opportunities", fake_opps)
    monkeypatch.setattr(vfat, "_fetch_chain_farms", fake_farms)
    rows, err, src = asyncio.run(vfat._fetch_chain(8453))
    assert src == "stale-cache"
    assert rows[0]["stale"] is True
    assert rows[0]["name"] == "WETH/USDC"
    assert "stale cache" in (err or "")


def test_gecko_429_continues_other_networks_and_keeps_stale(monkeypatch) -> None:
    geckoterminal._LAST_GOOD = [{"name": "OLD/USDC", "chain": "base", "pool_address": "0x1"}]
    geckoterminal._NETWORK_CACHE["base"] = [{"name": "OLD/USDC", "chain": "base", "gecko_network": "base", "pool_address": "0x1"}]
    seen: list[str] = []

    async def fake_payload(network: str, trending: bool = False):
        seen.append(network)
        if network == "base":
            return {"error": "HTTP 429 for gecko", "data": [], "included": []}
        return {"error": None, "data": [], "included": []}

    monkeypatch.setattr(geckoterminal, "_fetch_network_payload", fake_payload)
    pools, err = asyncio.run(geckoterminal.scan_geckoterminal(max_networks=4))
    assert seen[:4] == ["base", "hyperevm", "monad", "arbitrum"]
    assert any(p.get("stale") for p in pools)
    assert "429" in (err or "")
