"""0–100 alpha score for airdrop candidates. Pure function, no I/O."""

from __future__ import annotations

import math
from typing import Any

from app.airdrop.config import TARGET_CHAINS


def score_project(project: dict[str, Any]) -> dict[str, Any]:
    flags: list[str] = []
    score = 18.0
    funding = max(0.0, float(project.get("funding_usd") or 0))
    users = max(0.0, float(project.get("users_est") or 0))
    tvl = max(0.0, float(project.get("tvl_usd") or 0))
    momentum = float(project.get("tvl_change_7d_pct") or 0)
    has_token = bool(project.get("has_token"))
    chains = {str(c).lower() for c in (project.get("chains") or [])}

    score += min(28.0, math.log1p(funding / 1_000_000) * 9.0)
    value_per_user = (funding + tvl * 0.02) / max(users, 1.0)
    if users and users < 80_000 and value_per_user >= 150:
        score += 22.0
        flags.append("LOW_CROWD")
    elif users > 800_000:
        score -= 14.0
        flags.append("SATURATED")
    elif users:
        score += 6.0

    if momentum >= 5:
        score += 12.0
        flags.append("TVL_UP")
    elif momentum <= -10:
        score -= 8.0
        flags.append("TVL_DOWN")

    if has_token:
        score -= 18.0
        flags.append("TOKEN_LIVE")
    else:
        score += 16.0
        flags.append("PRE_TOKEN")

    if chains & TARGET_CHAINS:
        score += 10.0
        flags.append("TARGET_CHAIN")

    alpha = round(max(0.0, min(100.0, score)), 1)
    out = dict(project)
    out["alphaScore"] = alpha
    out["flags"] = flags
    out["value_per_user"] = round(value_per_user, 2)
    return out
