"""Merge seed projects with optional API rows, then score."""

from __future__ import annotations

import logging
from typing import Any

from app.airdrop.fetchers import fetch_protocol_index
from app.airdrop.scoring import score_project
from app.airdrop.seed import SEED_PROJECTS

logger = logging.getLogger("lp_alpha.airdrop")


def _apply_live(project: dict[str, Any], by_slug: dict[str, dict[str, Any]]) -> dict[str, Any]:
    slug = str(project.get("llama_slug") or "")
    live = by_slug.get(slug)
    if not live:
        return project
    out = dict(project)
    tvl = live.get("tvl")
    if isinstance(tvl, (int, float)) and tvl > 0:
        out["tvl_usd"] = float(tvl)
    change = live.get("change_7d")
    if isinstance(change, (int, float)):
        out["tvl_change_7d_pct"] = float(change)
    out["data_source"] = "seed+defillama"
    return out


async def ranked_projects() -> dict[str, Any]:
    """Always returns seed-backed rows. source tells the UI if live data merged."""
    source = "seed"
    by_slug: dict[str, dict[str, Any]] = {}
    try:
        rows = await fetch_protocol_index()
        for row in rows:
            if isinstance(row, dict) and row.get("slug"):
                by_slug[str(row["slug"])] = row
        if by_slug:
            source = "seed+defillama"
    except Exception as exc:
        logger.warning("airdrop rank fallback: %s", exc)
    ranked = []
    for raw in SEED_PROJECTS:
        try:
            merged = _apply_live(dict(raw), by_slug)
            merged.setdefault("data_source", "seed")
            ranked.append(score_project(merged))
        except Exception as exc:
            logger.warning("skip project %s: %s", raw.get("id"), exc)
    ranked.sort(key=lambda p: float(p.get("alphaScore") or 0), reverse=True)
    return {"source": source, "count": len(ranked), "projects": ranked}
