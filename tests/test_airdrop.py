"""Airdrop scoring stays isolated from the DeFi scanner."""

from app.airdrop.scoring import score_project
from app.airdrop.seed import SEED_PROJECTS


def test_pre_token_target_chain_outranks_live_token() -> None:
    pre = score_project(next(p for p in SEED_PROJECTS if p["id"] == "ostium"))
    live = score_project(next(p for p in SEED_PROJECTS if p["id"] == "gmx-v2"))
    assert pre["alphaScore"] > live["alphaScore"]
    assert "PRE_TOKEN" in pre["flags"]
    assert "TARGET_CHAIN" in pre["flags"]
    assert "TOKEN_LIVE" in live["flags"]
    assert 0 <= pre["alphaScore"] <= 100


def test_saturated_flag() -> None:
    crowded = score_project(
        {
            "funding_usd": 10_000_000,
            "users_est": 2_000_000,
            "tvl_usd": 10_000_000,
            "tvl_change_7d_pct": 0,
            "has_token": False,
            "chains": ["ethereum"],
        }
    )
    assert "SATURATED" in crowded["flags"]
