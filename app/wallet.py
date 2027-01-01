"""Read-only public wallet import. Never requests keys or signs transactions."""

from __future__ import annotations

import logging
import time
from typing import Any
from urllib.parse import urlencode

from app.clients.http_client import get_client
from app.core.validators import is_valid_evm_address
from app.privacy import address_fingerprint

logger = logging.getLogger("lp_alpha.wallet")

PROVIDERS = [
    {
        "name": "VFAT",
        "receives": "public wallet address",
        "purpose": "LP holdings, unclaimed fees, rewards, and Sickle performance when available",
        "url": "https://api.vfat.io",
    },
    {
        "name": "DefiLlama coins",
        "receives": "token contract addresses",
        "purpose": "USD marks for tokens and native gas",
        "url": "https://coins.llama.fi",
    },
    {
        "name": "Public chain RPC",
        "receives": "public wallet address and NFT manager addresses",
        "purpose": "recent closed-position burns and transaction receipts for gas",
        "url": "publicnode / Hyperliquid EVM RPC",
    },
]

CHAIN_META: dict[int, dict[str, str]] = {
    1: {"slug": "eth", "llama": "ethereum", "rpc": "https://ethereum-rpc.publicnode.com", "native": "coingecko:ethereum"},
    10: {"slug": "optimism", "llama": "optimism", "rpc": "https://optimism-rpc.publicnode.com", "native": "coingecko:ethereum"},
    56: {"slug": "bsc", "llama": "bsc", "rpc": "https://bsc-rpc.publicnode.com", "native": "coingecko:binancecoin"},
    8453: {"slug": "base", "llama": "base", "rpc": "https://base-rpc.publicnode.com", "native": "coingecko:ethereum"},
    42161: {"slug": "arbitrum", "llama": "arbitrum", "rpc": "https://arbitrum-one-rpc.publicnode.com", "native": "coingecko:ethereum"},
    43114: {"slug": "avax", "llama": "avax", "rpc": "https://avalanche-c-chain-rpc.publicnode.com", "native": "coingecko:avalanche-2"},
    999: {"slug": "hyperevm", "llama": "hyperliquid", "rpc": "https://rpc.hyperliquid.xyz/evm", "native": "coingecko:hyperliquid"},
}

MANAGERS: dict[int, dict[str, str]] = {
    1: {"0xc36442b4a4522e871399cd717abdd847ab11fe88": "Uniswap V3"},
    10: {"0xc36442b4a4522e871399cd717abdd847ab11fe88": "Uniswap V3"},
    56: {"0x7b8a01b39d58278b5de7e48c8449c9f4f5170613": "Uniswap V3"},
    8453: {
        "0x03a520b32c04bf3beef7beb72e919cf822ed34f1": "Uniswap V3",
        "0x827922686190790b37229fd06084350e74485b72": "Aerodrome Slipstream",
        "0xa990c6a764b73bf43cee5bb40339c3322fb9d55f": "Aerodrome Slipstream",
        "0xe1f8cd9ac4e4a65f54f38a5cdafca44f6dd68b53": "Aerodrome Slipstream",
        "0x4857db576ee0e45f10525ec59527bfd10beec60b": "Aero Slipstream",
        "0x46a15b0b27311cedf172ab29e4f4766fbe7f4364": "PancakeSwap V3",
    },
    42161: {"0xc36442b4a4522e871399cd717abdd847ab11fe88": "Uniswap V3"},
    999: {
        "0xead19ae861c29bbb2101e834922b2feee69b9091": "Project X",
        "0x39654a85a4c05127f5fd6ed22caec077a0fb1377": "Uniswap V3",
        "0x6eda206207c09e5428f281761ddc0d300851fbc8": "HyperSwap",
        "0xb3f77c5134d643483253d22e0ca24627ae42ed51": "Ramses",
    },
}

TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ZERO_TOPIC = "0x" + "0" * 64
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL = 45.0
_LOG_SPAN = {8453: 20000, 999: 1000, 1: 4000, 42161: 20000, 10: 20000, 56: 8000, 43114: 8000}


def tick_to_price(tick: int, decimals0: int, decimals1: int) -> float:
    return (1.0001 ** int(tick)) * (10 ** (int(decimals0) - int(decimals1)))


def _num(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n


def _units(raw: Any, decimals: int) -> float | None:
    try:
        return int(str(raw)) / (10 ** int(decimals))
    except (TypeError, ValueError):
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None


async def _get_json(url: str) -> tuple[Any | None, str | None]:
    try:
        client = await get_client()
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        resp = await client.get(url, timeout=25.0)
        if resp.status_code >= 400:
            return None, f"HTTP {resp.status_code}"
        return resp.json(), None
    except Exception as exc:
        return None, type(exc).__name__


async def _rpc(chain_id: int, method: str, params: list[Any]) -> tuple[Any | None, str | None]:
    meta = CHAIN_META.get(chain_id)
    if not meta:
        return None, "unsupported chain"
    try:
        client = await get_client()
        resp = await client.post(
            meta["rpc"],
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            timeout=20.0,
        )
        if resp.status_code >= 400:
            return None, f"RPC HTTP {resp.status_code}"
        payload = resp.json()
        if payload.get("error") or payload.get("result") is None:
            return None, "RPC missing result"
        return payload.get("result"), None
    except Exception as exc:
        return None, type(exc).__name__


def _pair_and_tokens(row: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    tokens = [t for t in (row.get("underlying") or []) if isinstance(t, dict)]
    symbols = [str(t.get("symbol") or "?").upper() for t in tokens[:2]]
    pair = "/".join(symbols) if symbols else "LP"
    return pair, tokens


def _value_legs(legs: list[Any], tokens: list[dict[str, Any]]) -> tuple[float | None, list[str]]:
    missing: list[str] = []
    total = 0.0
    priced = 0
    by_addr = {str(t.get("address") or "").lower(): t for t in tokens}
    for leg in legs or []:
        if not isinstance(leg, dict):
            continue
        token = by_addr.get(str(leg.get("token") or "").lower())
        if not token:
            missing.append("token metadata")
            continue
        qty = _units(leg.get("amount"), int(token.get("decimals") or 18))
        price = _num(token.get("price") or token.get("referencePrice"))
        if qty is None or price is None:
            missing.append(str(token.get("symbol") or "token") + " price")
            continue
        total += qty * price
        priced += 1
    if not legs:
        return 0.0, missing
    if priced == 0:
        return None, missing or ["position value"]
    return total, missing


def _range_from_nft(nft: dict[str, Any], tokens: list[dict[str, Any]]) -> dict[str, Any]:
    if len(tokens) < 2:
        return {}
    try:
        d0 = int(tokens[0].get("decimals"))
        d1 = int(tokens[1].get("decimals"))
        lower = tick_to_price(int(nft.get("tickLow")), d0, d1)
        upper = tick_to_price(int(nft.get("tickUp")), d0, d1)
    except (TypeError, ValueError):
        return {}
    if upper < lower:
        lower, upper = upper, lower
    full_range = int(nft.get("tickLow") or 0) <= -887000 or int(nft.get("tickUp") or 0) >= 887000
    if full_range or lower <= 0 or upper / max(lower, 1e-18) > 1e6:
        return {"full_range": True}
    return {"p_lower": lower, "p_upper": upper, "full_range": False}


def parse_open_positions(portfolio: dict[str, Any], chains: set[int]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in portfolio.get("farmBalances") or []:
        if not isinstance(item, dict):
            continue
        try:
            chain_id = int(item.get("chainId"))
        except (TypeError, ValueError):
            continue
        if chain_id not in chains:
            continue
        tokens_raw = item.get("underlying") or []
        if not isinstance(tokens_raw, list) or len(tokens_raw) < 2:
            continue
        pair, tokens = _pair_and_tokens(item)
        pos = item.get("position") if isinstance(item.get("position"), dict) else {}
        principal, miss_p = _value_legs(pos.get("principal") or [], tokens)
        fee_legs = pos.get("fees")
        if not isinstance(fee_legs, list):
            fee_legs = item.get("pendingRewards") or []
        fees, miss_f = _value_legs(fee_legs, tokens)
        rewards, miss_r = _value_legs(pos.get("rewards") or [], tokens)
        nft = item.get("nft") if isinstance(item.get("nft"), dict) else {}
        rng = _range_from_nft(nft, tokens) if nft else {}
        proto = item.get("protocol") if isinstance(item.get("protocol"), dict) else {}
        holding = pos.get("holding") if isinstance(pos.get("holding"), dict) else {}
        pool = pos.get("pool") if isinstance(pos.get("pool"), dict) else {}
        pool_address = pool.get("address") if pool.get("kind") == "address" else None
        missing = miss_p + miss_f + miss_r
        current = None if principal is None else principal + (fees or 0.0) + (rewards or 0.0)
        rows.append(
            {
                "status": "open",
                "kind": "snapshot",
                "chain_id": chain_id,
                "chain": CHAIN_META.get(chain_id, {}).get("slug", str(chain_id)),
                "protocol": proto.get("name") or item.get("type") or "LP",
                "pair": pair,
                "token_id": nft.get("id") or item.get("id"),
                "pool_address": pool_address or nft.get("poolAddress") or item.get("address"),
                "manager": nft.get("managerAddress"),
                "staked": bool(holding.get("staked")),
                "fee_tier": _fee_tier(item.get("currentFee") or item.get("fee"), str(item.get("type") or "")),
                "tick_low": nft.get("tickLow"),
                "tick_high": nft.get("tickUp"),
                "principal_usd": None if principal is None else round(principal, 2),
                "unclaimed_fees_usd": None if fees is None else round(fees, 2),
                "rewards_usd": None if rewards is None else round(rewards, 2),
                "current_value_usd": None if current is None else round(current, 2),
                "p_lower": rng.get("p_lower"),
                "p_upper": rng.get("p_upper"),
                "full_range": bool(rng.get("full_range")),
                "tick": item.get("tick"),
                "realized_profit_usd": None,
                "realized_note": "Cost basis is missing until VFAT performance or a complete mint-to-now history is available.",
                "missing": missing,
                "verified": False,
            }
        )
    return rows


def attach_performance(rows: list[dict[str, Any]], performance_rows: list[dict[str, Any]]) -> None:
    for row in rows:
        match = None
        for perf in performance_rows:
            if int(perf.get("chainId") or 0) != int(row.get("chain_id") or 0):
                continue
            if row.get("token_id") and str(perf.get("tokenId") or "") == str(row.get("token_id")):
                match = perf
                break
            if (
                not row.get("token_id")
                and row.get("pool_address")
                and str(perf.get("poolAddress") or "").lower() == str(row.get("pool_address") or "").lower()
            ):
                match = perf
                break
        if not match:
            continue
        pnl = _num(match.get("totalPnlUsd"))
        analytics = match.get("analytics") if isinstance(match.get("analytics"), dict) else {}
        fees = _num(analytics.get("feesUsd"))
        rewards = _num(analytics.get("emissionsUsd"))
        capital = _num((match.get("breakdown") or {}).get("grossContributionsUsd")) if isinstance(match.get("breakdown"), dict) else None
        row["provider_pnl_usd"] = None if pnl is None else round(pnl, 2)
        row["provider_fees_usd"] = None if fees is None else round(fees, 2)
        row["provider_rewards_usd"] = None if rewards is None else round(rewards, 2)
        row["capital_usd"] = None if capital is None else round(capital, 2)
        row["roi_pct"] = _num(match.get("roiPercent"))
        if pnl is not None:
            row["kind"] = "historical"
            row["realized_note"] = "VFAT reported PnL. Gas is subtracted only when a matching receipt can be verified."
            row["verified"] = str(analytics.get("pnlVsHodlStatus") or "") == "exact"
        hodl = _num(analytics.get("hodlBenchmarkUsd")) if analytics.get("pnlVsHodlStatus") == "exact" else None
        row["hodl_usd"] = None if hodl is None else round(hodl, 2)


async def _closed_burns(chain_id: int, wallet: str) -> tuple[list[dict[str, Any]], str | None]:
    managers = MANAGERS.get(chain_id) or {}
    if not managers:
        return [], "No manager list for this chain"
    head, err = await _rpc(chain_id, "eth_blockNumber", [])
    if err or not head:
        return [], err or "RPC head unavailable"
    end = int(head, 16)
    span = _LOG_SPAN.get(chain_id, 4000)
    start = max(0, end - span + 1)
    wallet_topic = "0x" + wallet.lower().replace("0x", "").rjust(64, "0")
    logs, log_err = await _rpc(
        chain_id,
        "eth_getLogs",
        [
            {
                "fromBlock": hex(start),
                "toBlock": hex(end),
                "address": list(managers),
                "topics": [TRANSFER_TOPIC, wallet_topic, ZERO_TOPIC],
            }
        ],
    )
    if log_err:
        return [], log_err
    closed: list[dict[str, Any]] = []
    for log in logs or []:
        if not isinstance(log, dict):
            continue
        topics = log.get("topics") or []
        if len(topics) < 4:
            continue
        token_id = str(int(topics[3], 16))
        manager = str(log.get("address") or "").lower()
        closed.append(
            {
                "status": "closed",
                "kind": "snapshot",
                "chain_id": chain_id,
                "chain": CHAIN_META.get(chain_id, {}).get("slug", str(chain_id)),
                "protocol": managers.get(manager, "LP"),
                "pair": f"NFT #{token_id}",
                "token_id": token_id,
                "manager": manager,
                "tx": log.get("transactionHash"),
                "realized_profit_usd": None,
                "realized_note": "Closed NFT found in the recent block window. Full mint-to-burn profit needs archive history and receipts.",
                "missing": ["cost basis", "complete history"],
                "verified": False,
                "coverage_blocks": span,
            }
        )
    return closed, None


_IMPORT_LOCK = None


async def import_wallet(address: str, chains: list[int] | None = None) -> dict[str, Any]:
    import asyncio

    global _IMPORT_LOCK
    if _IMPORT_LOCK is None:
        _IMPORT_LOCK = asyncio.Lock()
    async with _IMPORT_LOCK:
        return await _import_wallet(address, chains)


async def _import_wallet(address: str, chains: list[int] | None = None) -> dict[str, Any]:
    wallet = (address or "").strip()
    if not is_valid_evm_address(wallet):
        return {"ok": False, "error": "Enter a public 0x wallet address", "providers": PROVIDERS}
    wanted = set(chains or list(CHAIN_META))
    wanted = {c for c in wanted if c in CHAIN_META}
    fp = address_fingerprint(wallet) + ":" + ",".join(str(c) for c in sorted(wanted))
    cached = _CACHE.get(fp)
    now = time.time()
    if cached and cached[0] > now:
        out = dict(cached[1])
        out["open_positions"] = [dict(row) for row in out.get("open_positions") or []]
        out.update(await _fill_fee_estimates(out["open_positions"]))
        out["cached"] = True
        return out

    query = urlencode(
        {
            "addresses": wallet,
            "includePendingRewards": "true",
            "includePositionPerformance": "true",
            "includeLending": "false",
            "includeEnsNames": "false",
        }
    )
    portfolio, port_err = await _get_json(f"https://api.vfat.io/v4/portfolio?{query}")
    issues: list[str] = []
    if port_err or not isinstance(portfolio, dict):
        issues.append("VFAT portfolio unavailable")
        portfolio = {}
    opens = parse_open_positions(portfolio, wanted)
    perf_rows: list[dict[str, Any]] = []
    raw_perf = portfolio.get("positionPerformance")
    if isinstance(raw_perf, list):
        for block in raw_perf:
            if isinstance(block, dict):
                perf_rows.extend([p for p in (block.get("positions") or []) if isinstance(p, dict)])
    for chain_id in sorted(wanted):
        perf, perf_err = await _get_json(
            "https://api.vfat.io/v4/position-performance?"
            + urlencode({"adminAddress": wallet, "chainId": chain_id})
        )
        if perf_err:
            issues.append(f"VFAT performance unavailable on chain {chain_id}")
            continue
        if isinstance(perf, dict):
            perf_rows.extend([p for p in (perf.get("positions") or []) if isinstance(p, dict)])
    attach_performance(opens, perf_rows)
    fee_summary = await _fill_fee_estimates(opens)

    closed: list[dict[str, Any]] = []
    for chain_id in sorted(wanted):
        found, cerr = await _closed_burns(chain_id, wallet)
        if cerr:
            issues.append(f"Closed-position scan incomplete on {CHAIN_META[chain_id]['slug']}")
        closed.extend(found)

    # Closed rows that VFAT already marked closed.
    for perf in perf_rows:
        status = str(perf.get("status") or "").lower()
        if status in {"closed", "complete"} or perf.get("closedAt"):
            closed.append(
                {
                    "status": "closed",
                    "kind": "historical",
                    "chain_id": perf.get("chainId"),
                    "pair": perf.get("poolAddress") or "Closed LP",
                    "token_id": perf.get("tokenId"),
                    "provider_pnl_usd": _num(perf.get("totalPnlUsd")),
                    "realized_profit_usd": _num(perf.get("totalPnlUsd")),
                    "realized_note": "Provider-reported closed PnL. Transaction-receipt gas is not verified.",
                    "verified": False,
                    "missing": ["gas"] if _num(perf.get("totalPnlUsd")) is not None else ["pnl"],
                }
            )
    merged_closed: dict[str, dict[str, Any]] = {}
    for row in closed:
        key = f"{row.get('chain_id')}:{row.get('token_id') or row.get('pair')}"
        prev = merged_closed.get(key)
        if prev is None:
            merged_closed[key] = dict(row)
            continue
        if prev.get("realized_profit_usd") is None and row.get("realized_profit_usd") is not None:
            prev["realized_profit_usd"] = row.get("realized_profit_usd")
            prev["provider_pnl_usd"] = row.get("provider_pnl_usd")
            prev["realized_note"] = row.get("realized_note")
            prev["kind"] = row.get("kind") or prev.get("kind")
        merged_closed[key] = prev
    closed = list(merged_closed.values())

    result = {
        "ok": True,
        "cached": False,
        "read_only": True,
        "fingerprint": fp,
        "providers": PROVIDERS,
        "privacy": (
            "Only a public address is used. This server does not store the address or share one visitor's "
            "import with another visitor. External providers receive the address to answer the lookup."
        ),
        "open_positions": opens,
        "closed_positions": closed,
        **fee_summary,
        "open_count": len(opens),
        "closed_count": len(closed),
        "issues": issues,
        "coverage_note": (
            "Open LP rows come from VFAT farm balances. Closed rows cover a recent RPC window and any "
            "VFAT closed performance. Older closed positions can be missing."
        ),
    }
    _CACHE[fp] = (now + _CACHE_TTL, dict(result))
    logger.info("wallet import finished fingerprint=%s open=%s closed=%s", fp, len(opens), len(closed))
    return result


def _fee_tier(raw: Any, farm_type: str = "") -> float | None:
    from app.clients.vfat import _fee_decimal

    fee = _fee_decimal(raw)
    # A curve fee is stored on another scale. Swap fees above 5% are not usable.
    if fee is not None and 0 < fee <= 0.05:
        return fee
    if "V2" in farm_type.upper():
        return 0.003
    return None


def _tick_pct(tick: int, spot: int) -> float:
    return (1.0001 ** (tick - spot) - 1.0) * 100.0


def _fee_quote(chain: str, address: str) -> dict[str, Any] | None:
    """Fee APR and the band that APR was quoted for. Gauge rewards are not fees."""
    from app.cache import SCAN_CACHE
    from app.core.wide import concentration

    wanted = address.lower()
    pool = next(
        (
            row
            for row in SCAN_CACHE.get("pools") or []
            if str(row.get("chain") or "") == chain and str(row.get("pool_address") or "").lower() == wanted
        ),
        None,
    )
    if not pool:
        return None
    fee = pool.get("direct_fee_apr")
    prior = pool.get("fee_prior_week_apr")
    try:
        fee_apr = float(fee)
    except (TypeError, ValueError):
        return None
    if prior is not None:
        try:
            fee_apr = min(fee_apr, float(prior))
        except (TypeError, ValueError):
            pass
    if fee_apr < 0:
        return None
    # A stored 0 can mean the fee was never measured. Only a positive rate
    # capped by a real zero week is a confirmed zero.
    if fee_apr == 0:
        try:
            measured = float(fee) > 0 and prior is not None and float(prior) == 0
        except (TypeError, ValueError):
            measured = False
        if not measured:
            return None
        return {"fee_apr": 0.0, "quoted": 1.0, "full": True, "zero": True}
    full = (
        pool.get("pool_type") in {"volatile", "stable"}
        or pool.get("liquidity_model") == "v2"
        or (
            pool.get("fee_band_min_pct") is None
            and pool.get("apr_band_min_pct") is None
            and pool.get("concentrated_liquidity") is not True
        )
    )
    lo = pool.get("fee_band_min_pct")
    hi = pool.get("fee_band_max_pct")
    if lo is None or hi is None:
        if pool.get("yield_route") == "gauge":
            return None
        lo, hi = pool.get("apr_band_min_pct"), pool.get("apr_band_max_pct")
    if full or lo is None or hi is None:
        if not full and (lo is None or hi is None):
            return None
        quoted = 1.0
    else:
        quoted = concentration(float(lo), float(hi))
    if quoted <= 0:
        return None
    return {"fee_apr": fee_apr, "quoted": quoted, "full": full}


def _position_fee(row: dict[str, Any]) -> None:
    from app.core.wide import concentration

    row["monthly_fee_usd"] = None
    row["fee_month_note"] = "unknown"
    if row.get("staked"):
        row["monthly_fee_usd"] = 0.0
        row["fee_month_note"] = "staked"
        return
    principal = row.get("principal_usd")
    address = str(row.get("pool_address") or "")
    if principal is None or not address:
        return
    quote = _fee_quote(str(row.get("chain") or ""), address)
    if not quote:
        return
    if quote.get("zero"):
        row["monthly_fee_usd"] = 0.0
        row["fee_apr_used"] = 0.0
        row["fee_month_note"] = "estimate"
        return
    try:
        tick = int(row["tick"])
        low = int(row["tick_low"])
        high = int(row["tick_high"])
    except (KeyError, TypeError, ValueError):
        tick = low = high = None
    if tick is not None and not quote["full"]:
        if tick < low or tick >= high:
            row["monthly_fee_usd"] = 0.0
            row["fee_month_note"] = "out_of_range"
            return
        if low <= -887000 or high >= 887000:
            conc = 1.0
        else:
            conc = concentration(_tick_pct(low, tick), _tick_pct(high, tick))
    elif quote["full"] or row.get("full_range"):
        conc = 1.0
    else:
        return
    apr = quote["fee_apr"] * conc / quote["quoted"]
    row["monthly_fee_usd"] = round(float(principal) * apr / 100.0 / 12.0, 2)
    row["fee_apr_used"] = round(apr, 2)
    row["fee_month_note"] = "estimate"


def _monthly_fee_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    for row in rows:
        _position_fee(row)
    known = [row["monthly_fee_usd"] for row in rows if row.get("monthly_fee_usd") is not None]
    return {
        "monthly_fee_usd": round(sum(known), 2) if known else None,
        "monthly_fee_known": len(known),
        "monthly_fee_missing": len(rows) - len(known),
    }


_GECKO_NETWORK = {"eth": "eth", "avax": "avax", "bsc": "bsc", "base": "base", "arbitrum": "arbitrum", "optimism": "optimism", "hyperevm": "hyperevm"}
_GECKO_GATE = None


async def _pool_day(chain: str, address: str) -> tuple[float, float] | None:
    """Last-day volume and liquidity in USD, or None when the pool is unknown."""
    import asyncio

    from app.clients.http_client import safe_get_json_detail

    global _GECKO_GATE
    if _GECKO_GATE is None:
        _GECKO_GATE = asyncio.Semaphore(3)
    from app.clients.dexscreener import fetch_pair

    pair = await fetch_pair(chain, address)
    if pair:
        vol_raw = (pair.get("volume") or {}).get("h24")
        liq_raw = (pair.get("liquidity") or {}).get("usd")
        if vol_raw is not None and liq_raw is not None:
            try:
                volume = float(vol_raw)
                liquidity = float(liq_raw)
            except (TypeError, ValueError):
                volume = liquidity = 0.0
            if liquidity > 0 and volume >= 0:
                return volume, liquidity
    network = _GECKO_NETWORK.get(chain)
    if not network:
        return None
    url = f"https://api.geckoterminal.com/api/v2/networks/{network}/pools/{address}"
    async with _GECKO_GATE:
        data, err = await safe_get_json_detail(url)
    if err or not isinstance(data, dict):
        return None
    attr = ((data.get("data") or {}).get("attributes") or {})
    try:
        volume = float((attr.get("volume_usd") or {}).get("h24") or 0)
        liquidity = float(attr.get("reserve_in_usd") or 0)
    except (TypeError, ValueError):
        return None
    if liquidity <= 0 or volume < 0:
        return None
    return volume, liquidity


async def _fee_from_market(row: dict[str, Any]) -> None:
    """When the pool is not in the scan, estimate full-range fee APR from the last day of volume."""
    from app.core.wide import concentration

    if row.get("staked") or row.get("principal_usd") is None:
        return
    address = str(row.get("pool_address") or "")
    fee = row.get("fee_tier")
    if not address or not fee:
        return
    day = await _pool_day(str(row.get("chain") or ""), address)
    if not day:
        return
    volume, liquidity = day
    full_apr = volume * float(fee) / liquidity * 365.0 * 100.0
    if full_apr < 0 or full_apr > 5000:
        return
    try:
        tick = int(row["tick"])
        low = int(row["tick_low"])
        high = int(row["tick_high"])
    except (KeyError, TypeError, ValueError):
        tick = low = high = None
    if tick is not None:
        if tick < low or tick >= high:
            row["monthly_fee_usd"] = 0.0
            row["fee_month_note"] = "out_of_range"
            return
        conc = 1.0 if low <= -887000 or high >= 887000 else concentration(_tick_pct(low, tick), _tick_pct(high, tick))
    elif row.get("full_range") or (row.get("tick") is None and row.get("tick_low") is None and row.get("tick_high") is None):
        conc = 1.0
    else:
        return
    apr = full_apr * conc
    row["monthly_fee_usd"] = round(float(row["principal_usd"]) * apr / 100.0 / 12.0, 2)
    row["fee_apr_used"] = round(apr, 2)
    row["fee_month_note"] = "estimate"


async def _fill_fee_estimates(rows: list[dict[str, Any]]) -> dict[str, Any]:
    import asyncio

    _monthly_fee_summary(rows)
    missing = [row for row in rows if row.get("fee_month_note") == "unknown"]
    if missing:
        await asyncio.gather(*(_fee_from_market(row) for row in missing))
    known = [row["monthly_fee_usd"] for row in rows if row.get("monthly_fee_usd") is not None]
    return {
        "monthly_fee_usd": round(sum(known), 2) if known else None,
        "monthly_fee_known": len(known),
        "monthly_fee_missing": len(rows) - len(known),
    }


def clear_wallet_cache() -> None:
    _CACHE.clear()
