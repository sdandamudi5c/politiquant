"""
Durable SQLite store — congressional trades + ML score history.

Why a SECOND database file (politiquant.db, not cache.db):
  cache.db holds throwaway caches and is the file people delete to "clear the
  cache". Score history is months of accumulated ML training data that cannot
  be re-fetched — losing it means starting the model from zero. Keeping the two
  apart means clearing caches can never destroy training data.

Why SQLite instead of the previous JSON files:
  - Appending one row no longer rewrites the whole file. score_history.json was
    ~982 bytes/record; a 7,000-stock daily scan rewrote ~7 MB every save and
    grew ~1.7 GB/year, so every save got slower.
  - Writes are atomic and transactional: a crash mid-write cannot truncate the
    data (plain json.dump could).
  - Two writers (the Streamlit app and a cron scan) no longer clobber each
    other — SQLite locks; last-writer-wins JSON did not.
  - Indexed lookups by ticker/date instead of scanning every record.

Paths are absolute (relative paths in the old scraper meant the data you read
depended on which folder the process was launched from).

Tables
------
    trades         one row per disclosed trade, grouped by doc_id (the filing)
    score_records  one row per (ticker, scored_date) with its factor breakdown
    meta           small key/value JSON blobs (ML model, fetched_at)
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime

_DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(_DIR, "politiquant.db")

_local = threading.local()
_INIT_LOCK = threading.Lock()
_INITIALISED = False

# Trade columns, in insert order. Kept flat so the dicts the scrapers already
# produce round-trip unchanged.
_TRADE_COLS = ("doc_id", "chamber", "name", "state", "party", "ticker", "asset_name",
               "transaction_type", "transaction_date", "disclosure_date", "amount")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    row_id           INTEGER PRIMARY KEY,
    doc_id           TEXT,
    chamber          TEXT,
    name             TEXT,
    state            TEXT,
    party            TEXT,
    ticker           TEXT,
    asset_name       TEXT,
    transaction_type TEXT,
    transaction_date TEXT,
    disclosure_date  TEXT,
    amount           TEXT
);
CREATE INDEX IF NOT EXISTS idx_trades_doc     ON trades(doc_id);
CREATE INDEX IF NOT EXISTS idx_trades_ticker  ON trades(ticker);
CREATE INDEX IF NOT EXISTS idx_trades_disc    ON trades(disclosure_date);
CREATE INDEX IF NOT EXISTS idx_trades_name    ON trades(name);

CREATE TABLE IF NOT EXISTS score_records (
    id                TEXT PRIMARY KEY,
    scored_date       TEXT NOT NULL,
    ticker            TEXT NOT NULL,
    price_at_score    REAL,
    total_score       REAL,
    factor_pts        TEXT,
    outcome_date      TEXT,
    price_at_outcome  REAL,
    actual_return_pct REAL,
    backfilled        INTEGER DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_score_ticker_date ON score_records(ticker, scored_date);
CREATE INDEX IF NOT EXISTS idx_score_pending ON score_records(actual_return_pct, scored_date);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _conn() -> sqlite3.Connection:
    """Thread-local connection; creates the schema once per process."""
    global _INITIALISED
    if getattr(_local, "conn", None) is None:
        c = sqlite3.connect(DB_FILE, check_same_thread=False, timeout=30)
        c.execute("PRAGMA busy_timeout=30000")    # wait out a concurrent scan
        # Switching journal mode needs a brief exclusive lock and does NOT honour
        # the busy timeout, so a connection opened while another is writing fails
        # instantly with "database is locked". Only the first connection has to
        # set it; everyone after that just reads the value.
        try:
            current = (c.execute("PRAGMA journal_mode").fetchone() or [""])[0]
            if str(current).lower() != "wal":
                c.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            pass                                   # another writer is mid-transaction
        c.execute("PRAGMA synchronous=NORMAL")
        c.row_factory = sqlite3.Row
        _local.conn = c
    if not _INITIALISED:
        with _INIT_LOCK:
            if not _INITIALISED:
                _local.conn.executescript(_SCHEMA)
                # Added after first release; ignore the error when it exists.
                try:
                    _local.conn.execute(
                        "ALTER TABLE score_records ADD COLUMN backfilled INTEGER DEFAULT 0")
                except sqlite3.OperationalError:
                    pass
                _local.conn.commit()
                _INITIALISED = True
    return _local.conn


def _reset_for_tests(path: str) -> None:
    """Point the store at another file (tests only)."""
    global DB_FILE, _INITIALISED, _local
    DB_FILE = path
    _INITIALISED = False
    _local = threading.local()


# ── meta ───────────────────────────────────────────────────────────────────────

def get_meta(key: str, default=None):
    row = _conn().execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    if not row:
        return default
    try:
        return json.loads(row[0])
    except Exception:
        return default


def set_meta(key: str, value) -> None:
    c = _conn()
    c.execute("INSERT INTO meta(key, value) VALUES(?, ?) "
              "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
              (key, json.dumps(value)))
    c.commit()


# ── trades ─────────────────────────────────────────────────────────────────────

def _row_to_trade(row: sqlite3.Row) -> dict:
    d = {k: row[k] for k in _TRADE_COLS}
    if not d.get("party"):
        d.pop("party", None)      # party is added later by party_lookup.enrich_trades
    return d


def load_trades() -> list[dict]:
    """All trades, newest transaction first (same order the JSON cache used)."""
    try:
        rows = _conn().execute(
            "SELECT * FROM trades ORDER BY transaction_date DESC").fetchall()
    except Exception:
        return []
    return [_row_to_trade(r) for r in rows]


def count_trades() -> int:
    return _conn().execute("SELECT COUNT(*) FROM trades").fetchone()[0]


def upsert_trades(trades: list[dict]) -> int:
    """
    Insert `trades`, replacing every existing row that shares their doc_id.

    This mirrors the old merge (dedupe by doc_id, keep everything else) but
    touches only the filings that were just parsed, instead of rewriting the
    whole file. Duplicate rows inside one filing are preserved — a member can
    genuinely file two purchases of one stock on one day.
    """
    if not trades:
        return 0
    c = _conn()
    doc_ids = {t.get("doc_id") for t in trades if t.get("doc_id")}
    with c:                                      # one transaction: all or nothing
        if doc_ids:
            c.executemany("DELETE FROM trades WHERE doc_id=?", [(d,) for d in doc_ids])
        c.executemany(
            f"INSERT INTO trades ({','.join(_TRADE_COLS)}) "
            f"VALUES ({','.join('?' * len(_TRADE_COLS))})",
            [tuple(t.get(col) for col in _TRADE_COLS) for t in trades])
    set_meta("trades_fetched_at", datetime.utcnow().isoformat())
    return len(trades)


def replace_all_trades(trades: list[dict]) -> int:
    """Wipe and rewrite every trade (migration / full rebuild)."""
    c = _conn()
    with c:
        c.execute("DELETE FROM trades")
    return upsert_trades(trades)


def trades_fetched_at() -> "str | None":
    return get_meta("trades_fetched_at")


# ── score history ──────────────────────────────────────────────────────────────

def _row_to_record(row: sqlite3.Row) -> dict:
    try:
        factors = json.loads(row["factor_pts"]) if row["factor_pts"] else {}
    except Exception:
        factors = {}
    return {
        "id": row["id"],
        "scored_date": row["scored_date"],
        "ticker": row["ticker"],
        "price_at_score": row["price_at_score"],
        "total_score": row["total_score"],
        "factor_pts": factors,
        "outcome_date": row["outcome_date"],
        "price_at_outcome": row["price_at_outcome"],
        "actual_return_pct": row["actual_return_pct"],
        "backfilled": bool(row["backfilled"]) if "backfilled" in row.keys() else False,
    }


def load_records(where: str = "", params: tuple = ()) -> list[dict]:
    sql = "SELECT * FROM score_records"
    if where:
        sql += f" WHERE {where}"
    sql += " ORDER BY scored_date"
    try:
        return [_row_to_record(r) for r in _conn().execute(sql, params).fetchall()]
    except Exception:
        return []


def tickers_scored_on(scored_date: str) -> set:
    rows = _conn().execute(
        "SELECT ticker FROM score_records WHERE scored_date=?", (scored_date,)).fetchall()
    return {r[0] for r in rows}


def insert_records(records: list[dict]) -> int:
    """
    Append score records. A (ticker, scored_date) already present is skipped,
    which is what the old 'skip tickers already recorded today' check did.
    """
    if not records:
        return 0
    c = _conn()
    with c:
        cur = c.executemany(
            "INSERT OR IGNORE INTO score_records "
            "(id, scored_date, ticker, price_at_score, total_score, factor_pts, "
            " outcome_date, price_at_outcome, actual_return_pct, backfilled) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            [(r["id"], r["scored_date"], r["ticker"], r.get("price_at_score"),
              r.get("total_score"), json.dumps(r.get("factor_pts") or {}),
              r.get("outcome_date"), r.get("price_at_outcome"), r.get("actual_return_pct"),
              1 if r.get("backfilled") else 0)
             for r in records])
        return cur.rowcount if cur.rowcount is not None else len(records)


def pending_outcomes(cutoff_date: str) -> list[dict]:
    """Records scored on/before cutoff_date that still have no resolved return."""
    return load_records(
        "actual_return_pct IS NULL AND price_at_score IS NOT NULL AND scored_date <= ?",
        (cutoff_date,))


def update_outcome(record_id: str, outcome_date: str, price: float, return_pct: float) -> None:
    c = _conn()
    with c:
        c.execute("UPDATE score_records SET outcome_date=?, price_at_outcome=?, "
                  "actual_return_pct=? WHERE id=?",
                  (outcome_date, price, return_pct, record_id))


def completed_records() -> list[dict]:
    return load_records("actual_return_pct IS NOT NULL")


def count_records(completed_only: bool = False, backfilled_only: bool = False) -> int:
    sql = "SELECT COUNT(*) FROM score_records"
    where = []
    if completed_only:
        where.append("actual_return_pct IS NOT NULL")
    if backfilled_only:
        where.append("backfilled = 1")
    if where:
        sql += " WHERE " + " AND ".join(where)
    return _conn().execute(sql).fetchone()[0]


def get_model() -> "dict | None":
    return get_meta("ml_model")


def set_model(model: "dict | None") -> None:
    set_meta("ml_model", model)


# ── one-time migration from the old JSON files ─────────────────────────────────

def migrate_json(trades_json: str = None, history_json: str = None,
                 backup: bool = True) -> dict:
    """
    Import the old JSON files once, then rename them to *.migrated.bak.

    Safe to call on every start: it does nothing when the tables already hold
    data, and nothing when the files are absent. Never deletes the originals.
    """
    trades_json = trades_json or os.path.join(_DIR, "cached_trades.json")
    history_json = history_json or os.path.join(_DIR, "score_history.json")
    done = {"trades": 0, "records": 0, "model": False}

    if os.path.exists(trades_json) and count_trades() == 0:
        try:
            with open(trades_json) as f:
                blob = json.load(f)
            rows = blob.get("trades", [])
            if rows:
                replace_all_trades(rows)
                if blob.get("fetched_at"):
                    set_meta("trades_fetched_at", blob["fetched_at"])
                done["trades"] = len(rows)
            if backup:
                os.rename(trades_json, trades_json + ".migrated.bak")
        except Exception as e:
            done["trades_error"] = str(e)

    if os.path.exists(history_json) and count_records() == 0:
        try:
            with open(history_json) as f:
                blob = json.load(f)
            recs = blob.get("records", [])
            if recs:
                insert_records(recs)
                done["records"] = len(recs)
            if blob.get("model"):
                set_model(blob["model"])
                done["model"] = True
            if backup:
                os.rename(history_json, history_json + ".migrated.bak")
        except Exception as e:
            done["records_error"] = str(e)

    return done
