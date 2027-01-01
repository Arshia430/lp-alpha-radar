import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def fast_background_scan(monkeypatch, tmp_path):
    from app import cache, database
    from app.core import ranges, wide

    ranges.clear_price_history()
    wide.reset()
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    database.init_db()

    async def fake_scan():
        cache.SCAN_CACHE["pools"] = [
            {
                "name": "TEST/USDC",
                "chain": "base",
                "alpha_score": 72,
                "pool_address": "0x1234567890123456789012345678901234567890",
            }
        ]
        cache.SCAN_CACHE["source_status"] = {
            "geckoterminal": {"count": 1, "error": None},
            "defillama": {"count": 0, "error": None},
            "vfat": {"count": 0, "error": None},
            "lighter": {"count": 1, "error": None},
            "hyperliquid": {"count": 1, "error": None},
        }
        cache.SCAN_CACHE["last_updated_utc"] = datetime.now(timezone.utc).isoformat()
        cache.SCAN_CACHE["is_refreshing"] = False

    monkeypatch.setattr(cache, "run_full_scan", fake_scan)

    async def fast_loop():
        await fake_scan()
        try:
            while True:
                await asyncio.sleep(3600)
        except asyncio.CancelledError:
            raise

    monkeypatch.setattr("app.main._refresh_loop", fast_loop)
    monkeypatch.setenv("NTFY_DISABLE_LOOP", "true")
    monkeypatch.setenv("NTFY_DRY_RUN", "true")
    monkeypatch.setenv("NTFY_ENABLED", "false")