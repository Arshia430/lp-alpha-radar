"""SQLite persistence for active LP positions."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Generator

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "lp_alpha.db"


def ensure_db_dir() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)


@contextmanager
def get_conn() -> Generator[sqlite3.Connection, None, None]:
    ensure_db_dir()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {r["name"] for r in rows}


def _migrate_positions(conn: sqlite3.Connection) -> None:
    cols = _table_columns(conn, "positions")
    if "quote_ticker" not in cols:
        conn.execute("ALTER TABLE positions ADD COLUMN quote_ticker TEXT DEFAULT 'USD'")
    if "base_ticker" not in cols:
        conn.execute("ALTER TABLE positions ADD COLUMN base_ticker TEXT DEFAULT ''")
    if "pool_address" not in cols:
        conn.execute("ALTER TABLE positions ADD COLUMN pool_address TEXT DEFAULT ''")


def init_db() -> None:
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                pair TEXT,
                chain TEXT,
                dex TEXT,
                mode TEXT NOT NULL,
                exempt_token TEXT DEFAULT 'none',
                lp_capital_usd REAL NOT NULL,
                p_lower REAL NOT NULL,
                p_upper REAL NOT NULL,
                volatile_is_token0 INTEGER DEFAULT 1,
                current_short_units REAL DEFAULT 0,
                hedge_ticker TEXT,
                base_ticker TEXT DEFAULT '',
                quote_ticker TEXT DEFAULT 'USD',
                hedge_venue TEXT,
                leverage REAL DEFAULT 10,
                entry_price REAL,
                portfolio_total_usd REAL,
                pool_address TEXT DEFAULT '',
                created_at TEXT DEFAULT (datetime('now'))
            )
            """
        )
        _migrate_positions(conn)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS watchlist (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pool_id TEXT UNIQUE,
                payload TEXT,
                created_at TEXT DEFAULT (datetime('now'))
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS alert_log (
                alert_key TEXT PRIMARY KEY,
                sent_at TEXT DEFAULT (datetime('now'))
            )
            """
        )


@dataclass
class PositionRow:
    id: int | None
    name: str
    pair: str
    chain: str
    dex: str
    mode: str
    exempt_token: str
    lp_capital_usd: float
    p_lower: float
    p_upper: float
    volatile_is_token0: bool
    current_short_units: float
    hedge_ticker: str
    hedge_venue: str
    leverage: float
    entry_price: float
    portfolio_total_usd: float
    quote_ticker: str = "USD"
    base_ticker: str = ""
    created_at: str | None = None
    pool_address: str = ""


def row_to_position(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["volatile_is_token0"] = bool(d.get("volatile_is_token0", 1))
    d.setdefault("quote_ticker", "USD")
    d.setdefault("base_ticker", d.get("hedge_ticker") or "")
    d.setdefault("pool_address", "")
    return d


def list_positions() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM positions ORDER BY id DESC").fetchall()
    return [row_to_position(r) for r in rows]


def insert_position(p: PositionRow) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO positions (
                name, pair, chain, dex, mode, exempt_token,
                lp_capital_usd, p_lower, p_upper, volatile_is_token0,
                current_short_units, hedge_ticker, base_ticker, quote_ticker,
                hedge_venue, leverage, entry_price, portfolio_total_usd, pool_address
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                p.name,
                p.pair,
                p.chain,
                p.dex,
                p.mode,
                p.exempt_token,
                p.lp_capital_usd,
                p.p_lower,
                p.p_upper,
                1 if p.volatile_is_token0 else 0,
                p.current_short_units,
                p.hedge_ticker,
                p.base_ticker or p.hedge_ticker,
                p.quote_ticker,
                p.hedge_venue,
                p.leverage,
                p.entry_price,
                p.portfolio_total_usd,
                p.pool_address,
            ),
        )
        return int(cur.lastrowid)


def delete_position(position_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM positions WHERE id = ?", (position_id,))
        return cur.rowcount > 0


def update_position(position_id: int, fields: dict[str, Any]) -> bool:
    allowed = {
        "lp_capital_usd",
        "p_lower",
        "p_upper",
        "current_short_units",
        "leverage",
        "quote_ticker",
        "base_ticker",
        "hedge_ticker",
        "pool_address",
    }
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return False
    cols = ", ".join(f"{k}=?" for k in updates)
    vals = list(updates.values()) + [position_id]
    with get_conn() as conn:
        cur = conn.execute(f"UPDATE positions SET {cols} WHERE id = ?", vals)
        return cur.rowcount > 0


def record_alert(alert_key: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO alert_log (alert_key, sent_at) VALUES (?, datetime('now'))",
            (alert_key,),
        )