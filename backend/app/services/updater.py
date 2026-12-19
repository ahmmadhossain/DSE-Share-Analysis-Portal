"""Keep the SQLite store current: fetch every DSE trading day after the last stored date up to today.

Run it any way you like; all three share this code and a file lock-free DB-level guard:
  * automatically by the backend's scheduler (daily after market close, and once at start-up if data is stale)
  * from Streamlit (Data page / sidebar "Refresh DSE data")      -> POST /api/v1/data/update
  * from the command line or Windows Task Scheduler            -> python scripts/update_dse_data.py

Idempotent: every bar is upserted on (symbol, timeframe, date), the window overlaps the last OVERLAP_DAYS already
stored, and corporate-action adjustments are recorded once per (symbol, ex_date).

Corporate actions. dse_data.csv is back-adjusted for bonus/rights issues, while the DSE archive is raw. DSE resets a
share's "yesterday close" (ycp) on the ex-date, so when ycp differs from our stored previous close by more than
ADJ_THRESHOLD, all earlier bars of that share are scaled by ratio = ycp / previous close. That keeps the history
continuous, which the indicators (RSI, MACD, Fibonacci anchors) need.

Market indices. The same run also fetches the DSEX and DS30 closing values from DSE's market-summary archive and stores
them as daily bars of 00DSEX and 00DS30, the codes dse_data.csv uses. The archive has the close and the change only, so
open = previous close (close - change, as in dse_data.csv), high/low = the larger/smaller of the two, and volume = the
market's total value in Taka (also as in dse_data.csv). Rows from dse_data.csv are never overwritten: a day is added
only when it is missing; rows this updater wrote itself are refreshed on the next run."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from dse_core import proc_lock
from dse_core.db import repository as repo
from dse_core.instruments import classify

from . import data_summary
from .dse_archive import SOURCE, DayEndRow, MarketSummaryRow, SourceError

log = logging.getLogger("backend.updater")
DHAKA = timezone(timedelta(hours=6))
OVERLAP_DAYS = 5
ADJ_THRESHOLD = 0.02
DEFAULT_START = date(2025, 2, 27)  # first day after dse_data.csv ends
INACTIVE_AFTER_DAYS = 120  # a code with no trade for this long is hidden from scans
FULL_MARKET_MIN_CODES = 100  # a day with at least this many codes counts as a complete market day
MAX_GAP_DAYS = 15  # longer runs without a complete day (longest Eid closures are ~11 days) = missing data
INDEX_SOURCE = "dse_index"
INDEX_HISTORY_START = date(2024, 12, 18)  # oldest day the market-summary archive has
INDEX_FIELDS = {"00DSEX": ("dsex", "dsex_change"), "00DS30": ("ds30", "ds30_change")}
_lock = threading.Lock()
_state: dict = {"running": False, "message": "idle", "last_result": None}


def coverage_start(conn: sqlite3.Connection) -> date | None:
    """Where the next update should start: just after the first hole in market-wide coverage since DEFAULT_START.
    Handles databases that have the CSV history plus a few recent days but nothing in between."""
    rows = conn.execute(
        """SELECT datetime FROM ohlcv WHERE timeframe='D' AND datetime >= ?
                           GROUP BY datetime HAVING COUNT(*) >= ? ORDER BY datetime""",
        ((DEFAULT_START - timedelta(days=60)).isoformat(), FULL_MARKET_MIN_CODES),
    ).fetchall()
    days = [date.fromisoformat(r[0]) for r in rows]
    if not days:
        return None
    for a, b in zip(days, days[1:]):
        if (b - a).days > MAX_GAP_DAYS:
            return a - timedelta(days=OVERLAP_DAYS)
    return days[-1] - timedelta(days=OVERLAP_DAYS)


def today_dhaka() -> date:
    return datetime.now(DHAKA).date()


def status(db_path: str | None = None) -> dict:
    """The updater's state in this process; with `db_path`, also `running` when another worker process is updating."""
    out = dict(_state)
    if db_path and not out["running"] and proc_lock.for_database(db_path, "update").held_elsewhere():
        out.update(running=True, message="updating (another worker process)")
    return out


def _db_file(conn: sqlite3.Connection) -> str:
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main":
            return row[2] or ""
    return ""


def purge_demo_data(conn: sqlite3.Connection) -> int:
    """Remove the synthetic demo set (and everything computed from it). Returns ohlcv rows removed."""
    syms = [r[0] for r in conn.execute("SELECT DISTINCT symbol FROM ohlcv WHERE source='synthetic'")]
    syms += [r[0] for r in conn.execute("SELECT symbol FROM tickers WHERE symbol LIKE 'DEMO%' AND name LIKE '%(synthetic)%'")]
    syms = sorted(set(syms))
    if not syms:
        return 0
    n = conn.execute(f"SELECT COUNT(*) FROM ohlcv WHERE symbol IN ({','.join('?' * len(syms))})", syms).fetchone()[0]  # nosec B608
    marks = ",".join("?" * len(syms))
    for t in (
        "market_structure",
        "fibonacci_levels",
        "trading_model_signals",
        "modern_model_outputs",
        "final_signals",
        "portfolio",
        "indicator_rsi",
        "indicator_macd",
        "indicator_money_flow",
        "indicator_volume",
    ):
        conn.execute(f"DELETE FROM {t} WHERE symbol IN ({marks})", syms)  # nosec B608
    conn.execute(f"DELETE FROM ohlcv WHERE symbol IN ({marks})", syms)  # nosec B608
    conn.execute(f"DELETE FROM tickers WHERE symbol IN ({marks})", syms)  # nosec B608
    conn.commit()
    repo.log_audit(conn, "demo_data_removed", None, {"symbols": syms, "ohlcv_rows": n})
    log.info("removed synthetic demo data: %s symbols, %s rows", len(syms), n)
    return n


def refresh_activity(conn: sqlite3.Connection, as_of: date | None = None) -> dict:
    """Mark codes active when they traded within INACTIVE_AFTER_DAYS of the newest stored day."""
    newest = repo.last_daily_date(conn)
    if not newest:
        return {"active": 0, "inactive": 0}
    ref = min(as_of or date.fromisoformat(newest), date.fromisoformat(newest))
    cutoff = (ref - timedelta(days=INACTIVE_AFTER_DAYS)).isoformat()
    conn.execute(
        """UPDATE tickers SET is_active = CASE WHEN COALESCE(
                        (SELECT MAX(datetime) FROM ohlcv o WHERE o.symbol=tickers.symbol AND o.timeframe='D'), '') >= ?
                    THEN 1 ELSE 0 END""",
        (cutoff,),
    )
    conn.commit()
    a = conn.execute("SELECT SUM(is_active), COUNT(*) FROM tickers").fetchone()
    return {"active": a[0] or 0, "inactive": (a[1] or 0) - (a[0] or 0)}


def apply_instrument_meta(conn: sqlite3.Connection, meta: dict[str, dict]) -> int:
    n = 0
    for sym, m in meta.items():
        if conn.execute("SELECT 1 FROM tickers WHERE symbol=?", (sym,)).fetchone():
            repo.upsert_ticker_meta(conn, sym, m.get("sector"), m.get("category"), m.get("asset_type"))
            n += 1
    conn.commit()
    return n


# --------------------------------------------------------------------------- corporate-action adjustment
def _factor(adjs: list[tuple[str, float]], d: str) -> float:
    f = 1.0
    for ex, r in adjs:
        if ex > d:
            f *= r
    return f


def _apply_adjustment(conn: sqlite3.Connection, sym: str, ex_date: str, ratio: float, prev_close: float, ycp: float) -> None:
    conn.execute(
        """UPDATE ohlcv SET open=ROUND(open*?,4), high=ROUND(high*?,4), low=ROUND(low*?,4), close=ROUND(close*?,4),
                    volume=ROUND(volume/?) WHERE symbol=? AND timeframe='D' AND datetime<?""",
        (ratio, ratio, ratio, ratio, ratio, sym, ex_date),
    )
    conn.execute("DELETE FROM ohlcv WHERE symbol=? AND source='derived'", (sym,))  # W/M rebuilt on next analysis
    conn.execute(
        "INSERT INTO price_adjustments (symbol, ex_date, ratio, prev_close, ycp) VALUES (?,?,?,?,?)", (sym, ex_date, ratio, prev_close, ycp)
    )
    repo.log_audit(
        conn, "price_adjustment", sym, {"ex_date": ex_date, "ratio": round(ratio, 6), "prev_close": prev_close, "ycp": ycp}, commit=False
    )


def store_rows(conn: sqlite3.Connection, rows: list[DayEndRow], adjust: bool = True) -> dict:
    """Upsert archive rows symbol by symbol in date order, detecting and applying corporate-action adjustments."""
    by_sym: dict[str, list[DayEndRow]] = defaultdict(list)
    for r in rows:
        by_sym[r.symbol].append(r)
    written, adjustments, new_symbols = 0, [], 0
    for sym, items in by_sym.items():
        items.sort(key=lambda r: r.date)
        if not conn.execute("SELECT 1 FROM tickers WHERE symbol=?", (sym,)).fetchone():
            m = classify(sym)
            repo.upsert_ticker_meta(conn, sym, m["sector"], m["category"], m["asset_type"], m["name"])
            new_symbols += 1
        adjs = [(a, b) for a, b in conn.execute("SELECT ex_date, ratio FROM price_adjustments WHERE symbol=?", (sym,))]
        known_ex = {a for a, _ in adjs}
        for r in items:
            if adjust and r.ycp and r.date not in known_ex:
                prev = conn.execute(
                    "SELECT close FROM ohlcv WHERE symbol=? AND timeframe='D' AND datetime<? ORDER BY datetime DESC LIMIT 1", (sym, r.date)
                ).fetchone()
                if prev and prev[0] > 0:
                    ratio = r.ycp * _factor(adjs, r.date) / prev[0]
                    if abs(ratio - 1) > ADJ_THRESHOLD:
                        _apply_adjustment(conn, sym, r.date, ratio, prev[0], r.ycp)
                        adjs.append((r.date, ratio))
                        known_ex.add(r.date)
                        adjustments.append({"symbol": sym, "ex_date": r.date, "ratio": round(ratio, 4)})
            f = _factor(adjs, r.date)
            repo.bulk_upsert_daily(
                conn,
                [
                    (
                        sym,
                        r.date,
                        round(r.open * f, 4),
                        round(r.high * f, 4),
                        round(r.low * f, 4),
                        round(r.close * f, 4),
                        round(r.volume / f),
                        r.value_mn,
                        r.trades,
                        SOURCE,
                    )
                ],
                commit=False,
            )
            written += 1
    conn.commit()
    return {"rows_written": written, "symbols": len(by_sym), "new_symbols": new_symbols, "adjustments": adjustments}


# --------------------------------------------------------------------------- market indices (DSEX, DS30)
def index_start(conn: sqlite3.Connection) -> date:
    """Where the index fetch starts: a few days before the older of the two indices' last stored day."""
    lasts = [conn.execute("SELECT MAX(datetime) FROM ohlcv WHERE symbol=? AND timeframe='D'", (sym,)).fetchone()[0] for sym in INDEX_FIELDS]
    if any(x is None for x in lasts):
        return INDEX_HISTORY_START
    return max(date.fromisoformat(min(lasts)[:10]) - timedelta(days=OVERLAP_DAYS), INDEX_HISTORY_START)


def store_index_rows(conn: sqlite3.Connection, rows: list[MarketSummaryRow]) -> dict:
    """Merge DSEX/DS30 closes into the stored history: missing days are added, days from dse_data.csv are kept as they are,
    and days this updater stored before are refreshed."""
    added = updated = 0
    for sym, (val, chg) in INDEX_FIELDS.items():
        if not conn.execute("SELECT 1 FROM tickers WHERE symbol=?", (sym,)).fetchone():
            m = classify(sym)
            repo.upsert_ticker_meta(conn, sym, m["sector"], m["category"], m["asset_type"], m["name"])
        for r in rows:
            close, change = getattr(r, val), getattr(r, chg)
            if not close or close <= 0:
                continue
            prev = round(close - change, 5) if change is not None else close
            value = round(r.total_value_mn * 1e6) if r.total_value_mn else 0
            bar = (
                round(prev, 5),
                round(max(prev, close), 5),
                round(min(prev, close), 5),
                round(close, 5),
                value,
                r.total_value_mn,
                r.total_trade,
            )
            old = conn.execute("SELECT source FROM ohlcv WHERE symbol=? AND timeframe='D' AND datetime=?", (sym, r.date)).fetchone()
            if old is None:
                conn.execute(
                    """INSERT INTO ohlcv (symbol, timeframe, datetime, open, high, low, close, volume, value, trades, source)
                       VALUES (?,'D',?,?,?,?,?,?,?,?,?)""",
                    (sym, r.date, *bar, INDEX_SOURCE),
                )
                added += 1
            elif old[0] == INDEX_SOURCE:
                conn.execute(
                    """UPDATE ohlcv SET open=?, high=?, low=?, close=?, volume=?, value=?, trades=?, fetched_at=datetime('now')
                       WHERE symbol=? AND timeframe='D' AND datetime=?""",
                    (*bar, sym, r.date),
                )
                updated += 1
        if added or updated:
            conn.execute("DELETE FROM ohlcv WHERE symbol=? AND source='derived'", (sym,))  # W/M rebuilt on next analysis
    conn.commit()
    return {"index_rows_added": added, "index_rows_updated": updated}


def update_indices(conn: sqlite3.Connection, client, end: date, progress=None) -> dict:
    """Fetch and merge DSEX/DS30 up to `end`. A failure here is reported but does not fail the share update."""
    start = index_start(conn)
    if start > end:
        return {"index_rows_added": 0, "index_rows_updated": 0}
    try:
        rows = client.market_summary(start, end, progress=progress)
    except SourceError as exc:
        log.warning("DSEX/DS30 not updated: %s", exc)
        return {"index_rows_added": 0, "index_rows_updated": 0, "index_error": str(exc)}
    out = store_index_rows(conn, rows)
    out["index_last_date"] = rows[-1].date if rows else None
    return out


# --------------------------------------------------------------------------- the update use case
def update_to_date(
    conn: sqlite3.Connection, client, end: date | None = None, start: date | None = None, actor: str = "system", progress=None
) -> dict:
    """Fetch [last stored date - OVERLAP_DAYS, end] from DSE and store it. Safe to call concurrently (second caller gets 'busy')."""
    if not _lock.acquire(blocking=False):
        return {"status": "busy", "message": "an update is already running"}
    plock = proc_lock.for_database(_db_file(conn), "update")
    if not plock.try_acquire():  # another API worker process is updating
        _lock.release()
        return {"status": "busy", "message": "an update is already running"}
    t0 = time.perf_counter()
    _state.update(running=True, message="starting", started_at=datetime.now(DHAKA).isoformat(timespec="seconds"))

    def note(msg: str) -> None:
        _state["message"] = msg
        if progress:
            progress(msg)

    run_id = None
    try:
        end = min(end or today_dhaka(), today_dhaka())
        last = repo.last_daily_date(conn)
        if start is None:
            start = coverage_start(conn) or DEFAULT_START
        if start > end:
            result = {"status": "ok", "message": "already up to date", "last_date": last, "rows_written": 0}
            if index_start(conn) <= end:  # shares are current but the indices are behind (e.g. a database from before they were fetched)
                result.update(update_indices(conn, client, end, progress=note))
                refresh_activity(conn)
            _state["last_result"] = result
            return result
        run_id = conn.execute("INSERT INTO ingest_runs (kind, message) VALUES ('api', ?)", (f"dse update {start}..{end}",)).lastrowid
        conn.commit()
        repo.log_audit(conn, "refresh_start", "dse", {"from": start.isoformat(), "to": end.isoformat()}, actor=actor)
        note(f"fetching {start} .. {end}")
        meta_n = 0
        try:
            meta_n = apply_instrument_meta(conn, client.instrument_meta())
        except SourceError as exc:  # metadata is nice-to-have; prices are what matter
            log.warning("instrument metadata not refreshed: %s", exc)
        rows, skipped = client.day_end(start, end, progress=note)
        note(f"storing {len(rows):,} rows")
        stored = store_rows(conn, rows)
        indices = update_indices(conn, client, end, progress=note)  # DSEX and DS30, in the same run
        activity = refresh_activity(conn)
        new_last = repo.last_daily_date(conn)
        result = {
            "status": "ok",
            "run_id": run_id,
            "from": start.isoformat(),
            "to": end.isoformat(),
            "last_date": new_last,
            "skipped_no_trade": skipped,
            "metadata_updated": meta_n,
            **stored,
            **indices,
            **activity,
            "seconds": round(time.perf_counter() - t0, 1),
        }
        conn.execute(
            "UPDATE ingest_runs SET finished_at=datetime('now'), status='ok', rows_written=?, rows_rejected=?, message=? WHERE id=?",
            (
                stored["rows_written"],
                skipped,
                f"dse {start}..{end}: last date {new_last}, {len(stored['adjustments'])} adjustments",
                run_id,
            ),
        )
        repo.log_audit(conn, "refresh_end", "dse", {k: v for k, v in result.items() if k != "adjustments"}, actor=actor)
        log.info("DSE update done: %s", {k: v for k, v in result.items() if k != "adjustments"})
        _state["last_result"] = result
        return result
    except Exception as exc:
        log.exception("DSE update failed")
        result = {"status": "failed", "message": str(exc), "run_id": run_id}
        if run_id:
            conn.execute(
                "UPDATE ingest_runs SET finished_at=datetime('now'), status='failed', message=? WHERE id=?", (str(exc)[:500], run_id)
            )
            conn.commit()
            repo.log_audit(conn, "refresh_failed", "dse", {"error": str(exc)[:500]}, actor=actor)
        _state["last_result"] = result
        return result
    finally:
        _state.update(running=False, message="idle")
        plock.release()
        _lock.release()


def _stored_status(conn: sqlite3.Connection) -> dict:
    """The parts of data_status read from the database (full scans of ohlcv; cached by data_summary)."""
    run = conn.execute(
        "SELECT id, kind, started_at, finished_at, status, rows_written, message FROM ingest_runs ORDER BY id DESC LIMIT 1"
    ).fetchone()
    counts = conn.execute("SELECT SUM(is_active), COUNT(*) FROM tickers").fetchone()
    return {
        "first_date": conn.execute("SELECT MIN(datetime) FROM ohlcv WHERE timeframe='D'").fetchone()[0],
        "last_date": repo.last_daily_date(conn),
        "coverage_start": coverage_start(conn),
        "rows_by_source": {r[0]: r[1] for r in conn.execute("SELECT source, COUNT(*) FROM ohlcv WHERE timeframe='D' GROUP BY source")},
        "active_symbols": counts[0] or 0,
        "total_symbols": counts[1] or 0,
        "adjustments": conn.execute("SELECT COUNT(*) FROM price_adjustments").fetchone()[0],
        "last_run": dict(run) if run else None,
    }


def data_status(conn: sqlite3.Connection) -> dict:
    st = data_summary.cached(conn, "data_status", lambda: _stored_status(conn))
    last, cov = st["last_date"], st["coverage_start"]
    today = today_dhaka()
    lag = (today - date.fromisoformat(last)).days if last else None
    gap_from = (cov + timedelta(days=OVERLAP_DAYS)).isoformat() if cov else None
    if gap_from and last and gap_from < (date.fromisoformat(last) - timedelta(days=MAX_GAP_DAYS)).isoformat():
        lag = (today - date.fromisoformat(gap_from)).days  # a hole in the middle counts as being behind
    return {
        "first_date": st["first_date"],
        "last_date": last,
        "complete_until": gap_from,
        "today": today.isoformat(),
        "days_behind": lag,
        "is_current": lag is not None and lag <= 3,
        "rows_by_source": dict(st["rows_by_source"]),
        "active_symbols": st["active_symbols"],
        "total_symbols": st["total_symbols"],
        "adjustments": st["adjustments"],
        "last_run": dict(st["last_run"]) if st["last_run"] else None,
        "updater": status(_db_file(conn)),
    }
