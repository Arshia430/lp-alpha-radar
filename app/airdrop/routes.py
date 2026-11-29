"""HTTP surface for the airdrop module only."""

from __future__ import annotations

from fastapi import APIRouter

from app.airdrop.service import ranked_projects

router = APIRouter(prefix="/api/airdrop", tags=["airdrop"])


@router.get("/projects")
async def api_airdrop_projects() -> dict:
    try:
        return await ranked_projects()
    except Exception as exc:
        return {"source": "seed-error", "count": 0, "projects": [], "error": str(exc)}
