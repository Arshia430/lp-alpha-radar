"""FastAPI app: API routes + static dashboard."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

load_dotenv()

from app import database
from app.cache import REFRESH_INTERVAL_SEC, cache_meta, get_cached_pools, run_full_scan, trigger_refresh
from app.clients import perps
from app.clients.http_client import close_client
from app.config import ISOLATED_LEVERAGE
from app.core import v3_math
from app.core.pool_intel import infer_quote_ticker
from app.core.calculator import simulate_range
from app.core.replay import run_replay
from app.core.risk_engine import PortfolioState, TradeProposal, evaluate_go_no_go, max_allowed_usd
from app.core.v3_math import V3PositionInputs
from app.positions_live import enrich_position
from app.privacy import install_privacy_logging, private_headers

logging.basicConfig(level=logging.INFO)
install_privacy_logging()

STATIC_DIR = Path(__file__).resolve().parent / "static"

_bg_task: asyncio.Task[None] | None = None
_alert_task: asyncio.Task[None] | None = None


async def _refresh_loop() -> None:
    await run_full_scan()
    while True:
        await asyncio.sleep(REFRESH_INTERVAL_SEC)
        await run_full_scan()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _bg_task, _alert_task
    database.init_db()
    from app.alerts import restore_positions_if_empty, start_alert_loop

    restore_positions_if_empty()
    _bg_task = asyncio.create_task(_refresh_loop())
    _alert_task = start_alert_loop()
    yield
    if _bg_task:
        _bg_task.cancel()
        try:
            await _bg_task
        except asyncio.CancelledError:
            pass
    if _alert_task:
        _alert_task.cancel()
        try:
            await _alert_task
        except asyncio.CancelledError:
            pass
    await close_client()


app = FastAPI(title="lp-alpha-radar", version="1.1.0", lifespan=lifespan)

try:
    from app.airdrop.routes import router as airdrop_router
    app.include_router(airdrop_router)
except Exception:
    logging.getLogger("lp_alpha.airdrop").exception("airdrop module disabled")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/airdrop")
async def airdrop_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "airdrop" / "index.html")


@app.get("/manifest.json")
async def manifest() -> FileResponse:
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")


class GoNoGoBody(BaseModel):
    pool: dict[str, Any] = Field(default_factory=dict)
    portfolio_total_usd: float = 100_000.0
    free_cash_usd: float = 100_000.0
    existing_heat: float = 0.0
    open_position_count: int = 0
    lp_capital_usd: float = 10_000.0
    p_now: float = 3000.0
    p_a: float = 2500.0
    p_b: float = 3500.0
    mode: str = "volatile_stable"
    exempt_token: str = "none"
    volatile_is_token0: bool = True
    current_short_units: float = 0.0
    leverage: float = ISOLATED_LEVERAGE


class PositionUpdateBody(BaseModel):
    lp_capital_usd: float | None = None
    p_lower: float | None = None
    p_upper: float | None = None
    current_short_units: float | None = None
    leverage: float | None = None
    quote_ticker: str | None = None
    base_ticker: str | None = None
    hedge_ticker: str | None = None


class PositionBody(BaseModel):
    name: str
    pair: str = ""
    chain: str = ""
    dex: str = ""
    mode: str = "volatile_stable"
    exempt_token: str = "none"
    lp_capital_usd: float
    p_lower: float
    p_upper: float
    volatile_is_token0: bool = True
    current_short_units: float = 0.0
    hedge_ticker: str = ""
    base_ticker: str = ""
    quote_ticker: str = "USD"
    hedge_venue: str = ""
    leverage: float = ISOLATED_LEVERAGE
    entry_price: float = 0.0
    portfolio_total_usd: float = 100_000.0
    pool_address: str = ""


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/scanner/pools")
async def api_scanner_pools(chain: str = "all") -> dict[str, Any]:
    pools = get_cached_pools(chain if chain != "all" else None)
    meta = cache_meta()
    return {
        "pools": pools,
        "count": len(pools),
        **meta,
    }


@app.post("/api/scanner/refresh")
async def api_scanner_refresh() -> dict[str, Any]:
    result = await trigger_refresh()
    meta = cache_meta()
    return {**result, **meta}


@app.get("/api/perps/{ticker}")
async def api_perps(ticker: str) -> dict[str, Any]:
    return await perps.get_mark_funding(ticker)


@app.post("/api/calculator/go-no-go")
async def api_go_no_go(body: GoNoGoBody) -> dict[str, Any]:
    pool = body.pool
    if body.p_b <= body.p_a or body.p_a <= 0 or body.lp_capital_usd <= 0:
        raise HTTPException(status_code=400, detail="Range must have upper > lower, and capital > 0")
    sym = pool.get("hedge_symbol") or pool.get("token0") or "ETH"
    hedge = await perps.get_mark_funding(str(sym))
    p_now = body.p_now or float(hedge.get("mark_px") or 0) or 1.0
    inputs = V3PositionInputs(
        lp_value_usd=body.lp_capital_usd,
        p_now=p_now,
        p_a=body.p_a,
        p_b=body.p_b,
        volatile_is_token0=body.volatile_is_token0,
        mode=body.mode,  # type: ignore[arg-type]
        exempt_token=body.exempt_token,  # type: ignore[arg-type]
    )
    snap = v3_math.compute_hedge_snapshot(inputs, body.current_short_units, body.leverage)
    ladder = v3_math.build_rebalance_ladder(inputs, body.leverage)
    exempt_usd = 0.0
    if body.mode == "volatile_volatile" and body.exempt_token != "none":
        exempt_usd = snap.volatile_units * p_now - snap.short_usd
        if exempt_usd < 0:
            exempt_usd = 0.0
    proposal = TradeProposal(
        lp_capital_usd=body.lp_capital_usd,
        perp_margin_usd=snap.isolated_margin_usd,
        trade_risk_pct=(
            (body.lp_capital_usd + snap.isolated_margin_usd) / body.portfolio_total_usd
            if body.portfolio_total_usd
            else 0
        ),
        unhedged_exempt_usd=exempt_usd,
        short_liquidation_price=snap.liquidation_price,
        p_b=body.p_b,
        pool_token0=str(pool.get("token0_symbol") or pool.get("token0", "")),
        pool_token1=str(pool.get("token1_symbol") or pool.get("token1", "")),
        funding_apr=float(hedge.get("funding_apr") or 0),
    )
    state = PortfolioState(
        total_portfolio_usd=body.portfolio_total_usd,
        existing_heat=body.existing_heat,
        open_position_count=body.open_position_count,
        free_cash_usd=body.free_cash_usd,
    )
    verdict = evaluate_go_no_go(state, proposal)
    apr = float(pool.get("total_real_apr") or pool.get("effective_apr") or pool.get("fee_apr") or 0)
    quoted_lo = quoted_hi = None
    spot = p_now or 1.0
    if pool.get("apr_band_min_pct") is not None and pool.get("apr_band_max_pct") is not None:
        quoted_lo = spot * (1.0 + float(pool["apr_band_min_pct"]) / 100.0)
        quoted_hi = spot * (1.0 + float(pool["apr_band_max_pct"]) / 100.0)
    sim = simulate_range(
        body.lp_capital_usd,
        apr,
        p_now,
        body.p_a,
        body.p_b,
        apr_already_concentrated=bool(pool.get("apr_already_concentrated")),
        quoted_lower=quoted_lo,
        quoted_upper=quoted_hi,
    )
    return {
        "verdict": verdict.decision,
        "violations": verdict.violations,
        "warnings": verdict.warnings,
        "freeze_risk": verdict.freeze_risk,
        "hedge": hedge,
        "snapshot": {
            "liquidity": snap.liquidity,
            "volatile_units": snap.volatile_units,
            "short_units": snap.short_units,
            "short_usd": snap.short_usd,
            "isolated_margin_usd": snap.isolated_margin_usd,
            "liquidation_price": snap.liquidation_price,
            "delta_drift_pct": snap.delta_drift_pct,
            "range_status": v3_math.range_status(p_now, body.p_a, body.p_b),
        },
        "ladder": [
            {
                "step": s.step,
                "price": s.price,
                "target_short_units": s.target_short_units,
                "delta_units": s.delta_units,
                "action": s.action,
                "highlight": s.highlight,
            }
            for s in ladder
        ],
        "simulation": sim,
        "max_allowed_usd": round(max_allowed_usd(state), 2),
    }


class SimulateBody(BaseModel):
    capital_usd: float = 10_000.0
    apr: float = 0.0
    p_now: float = 1.0
    p_lower: float = 0.95
    p_upper: float = 1.05
    apr_already_concentrated: bool = False
    quoted_lower: float | None = None
    quoted_upper: float | None = None


class ReplayBody(BaseModel):
    chain: str
    pool_address: str
    days: int = 7
    farm_type: str | None = None
    tick_spacing: int | None = None
    width_pct: float = 20.0
    pool: dict[str, Any] = Field(default_factory=dict)
    force: bool = False


@app.post("/api/calculator/simulate")
async def api_simulate(body: SimulateBody) -> dict[str, Any]:
    if body.p_upper <= body.p_lower or body.p_lower <= 0 or body.capital_usd <= 0:
        raise HTTPException(status_code=400, detail="Range must have upper > lower, and capital > 0")
    return simulate_range(
        body.capital_usd,
        body.apr,
        body.p_now,
        body.p_lower,
        body.p_upper,
        apr_already_concentrated=body.apr_already_concentrated,
        quoted_lower=body.quoted_lower,
        quoted_upper=body.quoted_upper,
    )


@app.post("/api/replay")
async def api_replay(body: ReplayBody) -> dict[str, Any]:
    """Read-only historical LP vs HODL replay. Does not touch wallets or funds."""
    result = await run_replay(
        chain=body.chain,
        pool_address=body.pool_address,
        days=body.days,
        farm_type=body.farm_type,
        tick_spacing=body.tick_spacing,
        width_pct=body.width_pct,
        pool_meta=body.pool,
        force=body.force,
    )
    return result


@app.get("/api/positions")
async def api_positions_list() -> dict[str, Any]:
    rows = database.list_positions()
    await perps.refresh_perp_cache()
    live = [await enrich_position(r) for r in rows]
    return {"positions": live}


@app.post("/api/positions")
async def api_positions_create(body: PositionBody) -> dict[str, Any]:
    base = body.base_ticker or body.hedge_ticker
    parts = body.pair.replace("-", "/").split("/")
    t0 = parts[0].strip() if parts else ""
    t1 = parts[1].strip() if len(parts) > 1 else ""
    pair_type = "volatile_volatile" if body.mode == "volatile_volatile" else "volatile_stable"
    quote = body.quote_ticker or infer_quote_ticker(t0, t1, pair_type)
    row = database.PositionRow(
        id=None,
        name=body.name,
        pair=body.pair,
        chain=body.chain,
        dex=body.dex,
        mode=body.mode,
        exempt_token=body.exempt_token,
        lp_capital_usd=body.lp_capital_usd,
        p_lower=body.p_lower,
        p_upper=body.p_upper,
        volatile_is_token0=body.volatile_is_token0,
        current_short_units=body.current_short_units,
        hedge_ticker=body.hedge_ticker or base,
        base_ticker=base,
        quote_ticker=quote,
        hedge_venue=body.hedge_venue,
        leverage=body.leverage,
        entry_price=body.entry_price,
        portfolio_total_usd=body.portfolio_total_usd,
        pool_address=body.pool_address or str(getattr(body, "pool_address", "") or ""),
    )
    pid = database.insert_position(row)
    from app.alerts import snapshot_positions

    snapshot_positions()
    return {"id": pid, "ok": True}


@app.put("/api/positions/{position_id}")
async def api_positions_update(position_id: int, body: PositionUpdateBody) -> dict[str, Any]:
    payload = body.model_dump(exclude_none=True)
    if not payload:
        raise HTTPException(status_code=400, detail="No fields to update")
    ok = database.update_position(position_id, payload)
    if not ok:
        raise HTTPException(status_code=404, detail="Position not found")
    from app.alerts import snapshot_positions

    snapshot_positions()
    return {"ok": True, "id": position_id}


@app.delete("/api/positions/{position_id}")
async def api_positions_delete(position_id: int) -> dict[str, Any]:
    ok = database.delete_position(position_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Position not found")
    from app.alerts import snapshot_positions

    snapshot_positions()
    return {"ok": True}


class PlanBody(BaseModel):
    pool: dict[str, Any] = Field(default_factory=dict)
    capital_usd: float = 1000.0
    p_now: float | None = None


class RangeCompareBody(BaseModel):
    pool: dict[str, Any] = Field(default_factory=dict)
    capital_usd: float = 1000.0
    p_now: float | None = None
    suggestions: list[dict[str, Any]] = Field(default_factory=list)


class HedgeReplayBody(BaseModel):
    chain: str
    token0_address: str
    token1_address: str
    p_lower: float
    p_upper: float
    capital_usd: float = 1000.0
    fee_apr: float = 0.0
    reward_apr: float = 0.0
    days: int = 30
    venue: str = "hyperliquid"
    ticker: str = "ETH"
    leverage: float = ISOLATED_LEVERAGE
    volatile_is_token0: bool = True
    apr_already_concentrated: bool = False


class RebalanceBody(BaseModel):
    p_now: float
    p_lower: float
    p_upper: float
    capital_usd: float
    fee_apr: float = 0.0
    chain: str = "base"
    new_lower: float | None = None
    new_upper: float | None = None
    fee_tier: float | None = None
    apr_already_concentrated: bool = False


class WalletImportBody(BaseModel):
    address: str
    chains: list[int] = Field(default_factory=list)


def _pool_spot(pool: dict[str, Any], fallback: float | None = None) -> float:
    if fallback and fallback > 0:
        return float(fallback)
    if pool.get("pair_type") == "volatile_volatile" and (pool.get("hedge") or {}).get("mark_px"):
        return float(pool["hedge"]["mark_px"])
    if float(pool.get("token0_price_usd") or 0) > 0:
        return float(pool["token0_price_usd"])
    if float((pool.get("hedge") or {}).get("mark_px") or 0) > 0:
        return float(pool["hedge"]["mark_px"])
    return 1.0


@app.post("/api/plan")
async def api_plan(body: PlanBody) -> dict[str, Any]:
    from app.core.calculator import concentrated_il_pct, simulate_range
    from app.core.profit import estimate_plan_profit
    from app.core.ranges import load_price_history, suggest_ranges

    pool = body.pool or {}
    capital = float(body.capital_usd or 0)
    if capital <= 0:
        raise HTTPException(status_code=400, detail="Enter an amount greater than 0")
    p_now = _pool_spot(pool, body.p_now)
    token0 = str(pool.get("token0_address") or "")
    token1 = str(pool.get("token1_address") or "")
    history, hist_err = (None, "token addresses missing")
    if token0 and token1:
        history, hist_err = await load_price_history(str(pool.get("chain") or ""), token0, token1, 30)
    daily = [px0 / px1 for _, px0, px1 in (history or []) if px0 > 0 and px1 > 0]
    quoted_lo = quoted_hi = None
    if pool.get("apr_band_min_pct") is not None and pool.get("apr_band_max_pct") is not None:
        quoted_lo = p_now * (1.0 + float(pool["apr_band_min_pct"]) / 100.0)
        quoted_hi = p_now * (1.0 + float(pool["apr_band_max_pct"]) / 100.0)
    suggestion = suggest_ranges(
        p_now=p_now,
        daily_prices=daily,
        quoted_lower=quoted_lo,
        quoted_upper=quoted_hi,
    )
    rec = suggestion["recommended"]
    apr = float(pool.get("net_apr") or pool.get("total_real_apr") or pool.get("fee_apr") or 0)
    reward = float(pool.get("reward_apr") or 0) if pool.get("yield_route") == "gauge" else 0.0
    fee_apr = float(pool.get("real_fee_apr") or pool.get("fee_apr") or apr)
    sim = simulate_range(
        capital,
        apr,
        p_now,
        float(rec["p_lower"]),
        float(rec["p_upper"]),
        apr_already_concentrated=bool(pool.get("apr_already_concentrated")),
        quoted_lower=quoted_lo,
        quoted_upper=quoted_hi,
    )
    il_usd = capital * concentrated_il_pct(p_now, p_now * 0.9, float(rec["p_lower"]), float(rec["p_upper"]))
    from app.core.rebalance import estimate_move_cost

    costs = estimate_move_cost(str(pool.get("chain") or ""), capital, pool.get("fee_tier"))
    hedge = pool.get("hedge") if isinstance(pool.get("hedge"), dict) else {}
    hedge_funding = None
    if hedge.get("hedgeable") and hedge.get("funding_apr") is not None:
        # Short notional is about half the LP for a volatile/stable range.
        hedge_funding = (capital * 0.5) * (float(hedge.get("funding_apr") or 0) / 100.0) * 30.0 / 365.0
    # −10% shock on a 50/50 volatile-stable hold.
    hodl_profit = capital * (0.5 * 0.9 + 0.5) - capital
    profit = estimate_plan_profit(
        capital_usd=capital,
        daily_yield_usd=float(sim["daily_yield_usd"]),
        days=30,
        il_usd=il_usd,
        reward_daily_usd=(capital * (reward / 100.0) / 365.0) if reward else 0.0,
        gas_usd=float(costs["gas_usd"]),
        swap_usd=float(costs["swap_usd"]),
        hedge_funding_usd=hedge_funding,
        hodl_profit_usd=hodl_profit,
    )
    return {
        "p_now": p_now,
        "capital_usd": capital,
        "recommended": rec,
        "suggestions": suggestion["suggestions"],
        "realized_vol_pct": suggestion["realized_vol_pct"],
        "vol_source": suggestion["vol_source"],
        "history_error": hist_err,
        "simulation": sim,
        "profit": profit,
        "kind": "estimate",
        "verified": False,
    }


@app.post("/api/ranges/compare")
async def api_range_compare(body: RangeCompareBody) -> dict[str, Any]:
    from app.core.ranges import compare_range_history, load_price_history, suggest_ranges

    pool = body.pool or {}
    p_now = _pool_spot(pool, body.p_now)
    suggestions = body.suggestions
    if not suggestions:
        token0 = str(pool.get("token0_address") or "")
        token1 = str(pool.get("token1_address") or "")
        history, _ = await load_price_history(str(pool.get("chain") or ""), token0, token1, 30)
        daily = [px0 / px1 for _, px0, px1 in (history or []) if px0 > 0 and px1 > 0]
        suggestions = suggest_ranges(p_now=p_now, daily_prices=daily)["suggestions"]
    return await compare_range_history(
        chain=str(pool.get("chain") or ""),
        pool_address=str(pool.get("pool_address") or ""),
        p_now=p_now,
        capital_usd=float(body.capital_usd or 1000),
        fee_apr=float(pool.get("real_fee_apr") or pool.get("fee_apr") or 0),
        reward_apr=float(pool.get("reward_apr") or 0),
        token0=str(pool.get("token0_address") or ""),
        token1=str(pool.get("token1_address") or ""),
        suggestions=suggestions,
        pool_meta=pool,
        apr_already_concentrated=bool(pool.get("apr_already_concentrated")),
    )


@app.post("/api/replay/hedge")
async def api_hedge_replay(body: HedgeReplayBody) -> dict[str, Any]:
    from app.core.hedge_replay import replay_lp_with_hedge

    return await replay_lp_with_hedge(
        chain=body.chain,
        token0=body.token0_address,
        token1=body.token1_address,
        p_lower=body.p_lower,
        p_upper=body.p_upper,
        capital_usd=body.capital_usd,
        fee_apr=body.fee_apr,
        reward_apr=body.reward_apr,
        days=body.days,
        venue=body.venue,
        ticker=body.ticker,
        leverage=body.leverage,
        volatile_is_token0=body.volatile_is_token0,
        apr_already_concentrated=body.apr_already_concentrated,
    )


@app.post("/api/rebalance/advice")
async def api_rebalance_advice(body: RebalanceBody) -> dict[str, Any]:
    from app.core.rebalance import advise_rebalance

    new_lower = body.new_lower if body.new_lower else body.p_now * 0.95
    new_upper = body.new_upper if body.new_upper else body.p_now * 1.05
    return advise_rebalance(
        p_now=body.p_now,
        p_lower=body.p_lower,
        p_upper=body.p_upper,
        capital_usd=body.capital_usd,
        fee_apr=body.fee_apr,
        chain=body.chain,
        new_lower=new_lower,
        new_upper=new_upper,
        fee_tier=body.fee_tier,
        apr_already_concentrated=body.apr_already_concentrated,
    )


@app.post("/api/wallet/import")
async def api_wallet_import(body: WalletImportBody) -> dict[str, Any]:
    from fastapi.responses import JSONResponse
    from app.wallet import import_wallet

    result = await import_wallet(body.address, body.chains or None)
    return JSONResponse(result, headers=private_headers())


@app.get("/api/alerts/status")
async def api_alert_status() -> dict[str, Any]:
    from app.alerts import ntfy_config

    return ntfy_config()


@app.post("/api/alerts/check")
async def api_alert_check() -> dict[str, Any]:
    from app.alerts import evaluate_once

    return await evaluate_once(send=False)


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")