"""Optional ntfy alerts for saved LP positions. Disabled unless configured."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app import database
from app.cache import get_cached_pools
from app.clients.http_client import get_client
from app.config import DELTA_DRIFT_ALERT, FUNDING_WARN_APR, NEAR_BOUND_PCT
from app.positions_live import enrich_position

logger = logging.getLogger("lp_alpha.alerts")

STATE_PATH = Path(__file__).resolve().parent.parent / "data" / "alert_state.json"
SNAPSHOT_PATH = Path(__file__).resolve().parent.parent / "data" / "positions_snapshot.json"
LIQ_DROP_PCT = 25.0
FUNDING_RISE_APR = 10.0

_loop_task: asyncio.Task[None] | None = None
_last_tvl: dict[str, float] = {}
_last_funding: dict[str, float] = {}
_memory_sent: dict[str, float] = {}


def ntfy_enabled() -> bool:
    flag = os.getenv("NTFY_ENABLED", "").strip().lower()
    topic = os.getenv("NTFY_TOPIC", "").strip()
    dry = os.getenv("NTFY_DRY_RUN", "").strip().lower() in {"1", "true", "yes"}
    if dry:
        return False
    return flag in {"1", "true", "yes"} and bool(topic)


def ntfy_config() -> dict[str, Any]:
    return {
        "enabled": ntfy_enabled(),
        "configured": bool(os.getenv("NTFY_TOPIC", "").strip()),
        "url": os.getenv("NTFY_URL", "https://ntfy.sh").rstrip("/"),
        "cooldown_sec": int(os.getenv("NTFY_COOLDOWN_SEC", "21600") or 21600),
        "dry_run": os.getenv("NTFY_DRY_RUN", "").strip().lower() in {"1", "true", "yes"},
        "ephemeral_note": (
            "SQLite and local alert state can reset on free hosts. Export positions JSON and set "
            "ALERT_POSITIONS_JSON so the monitor can restore after a restart. A reset may resend one alert."
        ),
    }


def _load_state() -> dict[str, Any]:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text())
        except (OSError, json.JSONDecodeError):
            return {}
    return {}


def _save_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state))


def snapshot_positions() -> None:
    SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    rows = database.list_positions()
    SNAPSHOT_PATH.write_text(json.dumps(rows))


def restore_positions_if_empty() -> int:
    if database.list_positions():
        return 0
    raw = os.getenv("ALERT_POSITIONS_JSON", "").strip()
    rows: list[dict[str, Any]] = []
    # An existing snapshot, including an empty one, means the user already changed positions.
    if SNAPSHOT_PATH.exists():
        raw = ""
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                rows = parsed
        except json.JSONDecodeError:
            logger.warning("ALERT_POSITIONS_JSON is not valid JSON")
    elif SNAPSHOT_PATH.exists():
        try:
            parsed = json.loads(SNAPSHOT_PATH.read_text())
            if isinstance(parsed, list):
                rows = parsed
        except (OSError, json.JSONDecodeError):
            rows = []
    restored = 0
    for row in rows:
        try:
            database.insert_position(
                database.PositionRow(
                    id=None,
                    name=str(row.get("name") or "restored"),
                    pair=str(row.get("pair") or row.get("name") or ""),
                    chain=str(row.get("chain") or ""),
                    dex=str(row.get("dex") or ""),
                    mode=str(row.get("mode") or "volatile_stable"),
                    exempt_token=str(row.get("exempt_token") or "none"),
                    lp_capital_usd=float(row.get("lp_capital_usd") or 0),
                    p_lower=float(row.get("p_lower") or 0),
                    p_upper=float(row.get("p_upper") or 0),
                    volatile_is_token0=bool(row.get("volatile_is_token0", True)),
                    current_short_units=float(row.get("current_short_units") or 0),
                    hedge_ticker=str(row.get("hedge_ticker") or ""),
                    hedge_venue=str(row.get("hedge_venue") or ""),
                    leverage=float(row.get("leverage") or 10),
                    entry_price=float(row.get("entry_price") or 0),
                    portfolio_total_usd=float(row.get("portfolio_total_usd") or 0),
                    quote_ticker=str(row.get("quote_ticker") or "USD"),
                    base_ticker=str(row.get("base_ticker") or ""),
                    pool_address=str(row.get("pool_address") or ""),
                )
            )
            restored += 1
        except (TypeError, ValueError):
            continue
    return restored


def _pool_tvl(position: dict[str, Any]) -> float | None:
    pools = get_cached_pools()
    addr = str(position.get("pool_address") or "").lower()
    name = str(position.get("pair") or position.get("name") or "").lower()
    chain = str(position.get("chain") or "").lower()
    for pool in pools:
        if addr and str(pool.get("pool_address") or "").lower() == addr:
            return float(pool.get("tvl_usd") or 0) or None
        if chain and str(pool.get("chain") or "").lower() == chain and str(pool.get("name") or "").lower() == name:
            return float(pool.get("tvl_usd") or 0) or None
    return None


def collect_alerts(live: dict[str, Any], prev_tvl: float | None, prev_funding: float | None) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    pid = live.get("id")
    name = live.get("name") or live.get("pair") or f"position {pid}"
    status = str(live.get("range_status") or "")
    def _dist(value: Any) -> float:
        if value is None or value == "":
            return 99.0
        return float(value)

    nearest = min(_dist(live.get("dist_to_lower_pct")), _dist(live.get("dist_to_upper_pct")))
    if status == "OUT OF RANGE":
        alerts.append({"key": f"{pid}:out_of_range", "severity": "high", "title": f"{name} left its range", "body": f"Mark {live.get('mark_px')} is outside {live.get('p_lower')}–{live.get('p_upper')}."})
    elif nearest <= NEAR_BOUND_PCT or status.startswith("NEAR"):
        alerts.append({"key": f"{pid}:near_range", "severity": "default", "title": f"{name} is near a range bound", "body": f"Closest bound is {nearest:.2f}% away."})
    drift = float(live.get("delta_drift_pct") or 0)
    if drift > DELTA_DRIFT_ALERT:
        alerts.append({"key": f"{pid}:hedge_drift", "severity": "high", "title": f"{name} hedge drifted", "body": f"Delta drift {drift:.1f}% is above {DELTA_DRIFT_ALERT}%."})
    funding = float(live.get("funding_apr") or 0)
    if funding < FUNDING_WARN_APR:
        alerts.append({"key": f"{pid}:funding_cost", "severity": "high", "title": f"{name} hedge funding is expensive", "body": f"Funding APR is {funding:.1f}%."})
    elif prev_funding is not None and (prev_funding - funding) >= FUNDING_RISE_APR:
        alerts.append({"key": f"{pid}:funding_rise", "severity": "default", "title": f"{name} funding cost rose", "body": f"Funding APR moved from {prev_funding:.1f}% to {funding:.1f}%."})
    tvl = _pool_tvl(live)
    if tvl and prev_tvl and prev_tvl > 0:
        drop = (prev_tvl - tvl) / prev_tvl * 100.0
        if drop >= LIQ_DROP_PCT:
            alerts.append({"key": f"{pid}:liquidity_drop", "severity": "high", "title": f"{name} pool liquidity dropped", "body": f"TVL fell {drop:.1f}% from the last check."})
    live["_tvl"] = tvl
    return alerts


def should_send(key: str, cooldown: int, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    state = _load_state()
    last = float((state.get("sent") or {}).get(key) or _memory_sent.get(key) or 0)
    return now - last >= cooldown


def mark_sent(key: str, now: float | None = None) -> None:
    now = time.time() if now is None else now
    _memory_sent[key] = now
    state = _load_state()
    sent = dict(state.get("sent") or {})
    sent[key] = now
    state["sent"] = sent
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    _save_state(state)
    database.record_alert(key)


async def publish_ntfy(title: str, body: str, severity: str = "default") -> bool:
    if not ntfy_enabled():
        return False
    cfg = ntfy_config()
    topic = os.getenv("NTFY_TOPIC", "").strip()
    token = os.getenv("NTFY_TOKEN", "").strip()
    headers = {"Title": title, "Priority": "high" if severity == "high" else "default", "Tags": "chart_with_downwards_trend"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        client = await get_client()
        resp = await client.post(f"{cfg['url']}/{topic}", content=body.encode("utf-8"), headers=headers, timeout=15.0)
        return resp.status_code < 300
    except Exception:
        logger.exception("ntfy publish failed")
        return False


async def evaluate_once(*, send: bool = True) -> dict[str, Any]:
    rows = database.list_positions()
    cooldown = ntfy_config()["cooldown_sec"]
    fired: list[dict[str, Any]] = []
    for row in rows:
        live = await enrich_position(row)
        pid = str(live.get("id"))
        alerts = collect_alerts(live, _last_tvl.get(pid), _last_funding.get(pid))
        if live.get("_tvl"):
            _last_tvl[pid] = float(live["_tvl"])
        _last_funding[pid] = float(live.get("funding_apr") or 0)
        for alert in alerts:
            if not should_send(alert["key"], cooldown):
                continue
            sent = False
            if send and ntfy_enabled():
                sent = await publish_ntfy(alert["title"], alert["body"], alert["severity"])
                if sent:
                    mark_sent(alert["key"])
            fired.append({**alert, "sent": sent})
    snapshot_positions()
    return {"checked": len(rows), "fired": fired, "ntfy": ntfy_config()}


async def alert_loop() -> None:
    interval = int(os.getenv("NTFY_POLL_SEC", "90") or 90)
    while True:
        try:
            if ntfy_enabled() or database.list_positions():
                await evaluate_once(send=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("alert loop failed")
        await asyncio.sleep(max(30, interval))


def start_alert_loop() -> asyncio.Task[None] | None:
    global _loop_task
    if os.getenv("NTFY_DISABLE_LOOP", "").strip().lower() in {"1", "true", "yes"}:
        return None
    _loop_task = asyncio.create_task(alert_loop())
    return _loop_task
