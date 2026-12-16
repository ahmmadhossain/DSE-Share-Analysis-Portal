"""Store and refresh company news, disclosures and financials from the DSE company pages.

Two jobs, both idempotent and incremental (every row is upserted on a stable key, nothing is ever deleted):

  * poll    one request to the market-wide news feed: stores any disclosure we do not have yet, then re-reads the
            company page of every share that just published results or a dividend (at most POLL_FOLLOW_UP pages).
  * refresh one company page per share (all active tradable shares, or a chosen subset). Shares read successfully
            within MIN_REFETCH_HOURS are skipped unless forced, so re-running after a failure only fetches what is left.

When the site cannot be reached nothing stored is touched: the pages keep showing the last data with its timestamp,
and the error is kept in news_jobs / company_fetch_log for the status panel."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime, timedelta

from dse_core.db import repository as repo

from .dse_archive import SourceError
from .dse_company import Announcement, CompanyPage, DSECompanyClient
from .updater import DHAKA

log = logging.getLogger("backend.company_data")
MIN_REFETCH_HOURS = 20
POLL_FOLLOW_UP = 10
FOLLOW_UP_TYPES = ("earnings", "dividend")
NEWS_COLUMNS = (
    "id", "source_id", "symbol", "published_date", "published_time", "category", "event_type", "title", "body",
    "record_date", "cash_dividend_pct", "stock_dividend_pct", "eps", "eps_prev", "nav", "sentiment", "sentiment_label",
)  # fmt: skip
PROFILE_COLUMNS = (
    "name", "sector", "category", "board", "year_end", "face_value", "paid_up_capital", "market_cap", "price", "eps", "nav",
    "pe", "dividend_yield", "free_float", "week_high52", "week_low52", "agm_date", "listing_year", "as_of",
)  # fmt: skip

_lock = threading.Lock()
_state: dict = {"running": False, "job": None, "message": "idle", "progress": None}


def now_dhaka() -> str:
    return datetime.now(DHAKA).strftime("%Y-%m-%d %H:%M:%S")


def state() -> dict:
    return dict(_state)


# ------------------------------------------------------------------------------------------------------- store
def store_announcements(conn: sqlite3.Connection, items: list[Announcement], commit: bool = True) -> dict:
    """Insert new items; for known ones only fill in what was missing (the feed's time of day, a category)."""
    new = []
    for a in items:
        r = a.record()
        cur = conn.execute(
            f"INSERT OR IGNORE INTO company_news ({','.join(NEWS_COLUMNS)}, fetched_at) VALUES ({','.join('?' * len(NEWS_COLUMNS))}, ?)",
            [*(r[c] for c in NEWS_COLUMNS), now_dhaka()],
        )
        if cur.rowcount:
            new.append(r)
        else:
            conn.execute(
                """UPDATE company_news SET published_time=COALESCE(published_time, ?), category=COALESCE(category, ?),
                   source_id=COALESCE(source_id, ?) WHERE id=?""",
                (r["published_time"], r["category"], r["source_id"], r["id"]),
            )
    if commit:
        conn.commit()
    return {"seen": len(items), "new": len(new), "new_items": new}


def store_company(conn: sqlite3.Connection, page: CompanyPage) -> dict:
    p = page.profile
    conn.execute(
        f"""INSERT INTO company_profile (symbol, {','.join(PROFILE_COLUMNS)}, share_pattern_json, interim_json, fetched_at)
            VALUES (?, {','.join('?' * len(PROFILE_COLUMNS))}, ?, ?, ?)
            ON CONFLICT(symbol) DO UPDATE SET {','.join(f'{c}=excluded.{c}' for c in PROFILE_COLUMNS)},
              share_pattern_json=excluded.share_pattern_json, interim_json=excluded.interim_json, fetched_at=excluded.fetched_at""",  # nosec B608
        [page.symbol, *(p.get(c) for c in PROFILE_COLUMNS), json.dumps(p.get("share_pattern")), json.dumps(page.interim), now_dhaka()],
    )
    for r in page.annual:
        conn.execute(
            """INSERT INTO company_financials (symbol, year, eps, eps_restated, nav, profit_mn, pe, dividend_text, dividend_yield, fetched_at)
               VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(symbol, year) DO UPDATE SET eps=excluded.eps, eps_restated=excluded.eps_restated,
               nav=excluded.nav, profit_mn=excluded.profit_mn, pe=excluded.pe, dividend_text=excluded.dividend_text,
               dividend_yield=excluded.dividend_yield, fetched_at=excluded.fetched_at""",
            (
                page.symbol,
                r["year"],
                r["eps"],
                r["eps_restated"],
                r["nav"],
                r["profit_mn"],
                r["pe"],
                r["dividend_text"],
                r["dividend_yield"],
                now_dhaka(),
            ),
        )
    for r in page.dividends:
        conn.execute(
            """INSERT INTO company_dividends (symbol, year, cash_pct, stock_pct, yield_pct, rights, fetched_at) VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(symbol, year) DO UPDATE SET cash_pct=excluded.cash_pct, stock_pct=excluded.stock_pct,
               yield_pct=excluded.yield_pct, rights=excluded.rights, fetched_at=excluded.fetched_at""",
            (page.symbol, r["year"], r["cash_pct"], r["stock_pct"], r["yield_pct"], r["rights"], now_dhaka()),
        )
    news = store_announcements(conn, page.announcements, commit=False)
    conn.commit()
    return {"announcements": news["seen"], "new_announcements": news["new"], "years": len(page.annual), "dividends": len(page.dividends)}


def _log_fetch(conn: sqlite3.Connection, symbol: str, ok: bool, message: str | None, announcements: int | None) -> None:
    ts = now_dhaka()
    conn.execute(
        """INSERT INTO company_fetch_log (symbol, last_attempt, last_success, status, message, announcements) VALUES (?,?,?,?,?,?)
           ON CONFLICT(symbol) DO UPDATE SET last_attempt=excluded.last_attempt,
             last_success=COALESCE(excluded.last_success, company_fetch_log.last_success), status=excluded.status,
             message=excluded.message, announcements=COALESCE(excluded.announcements, company_fetch_log.announcements)""",
        (symbol, ts, ts if ok else None, "ok" if ok else "failed", message, announcements),
    )
    conn.commit()


def _job(conn: sqlite3.Connection, job: str, status: str, message: str, details: dict | None = None, started: str | None = None) -> None:
    conn.execute(
        """INSERT INTO news_jobs (job, started_at, finished_at, status, message, details_json) VALUES (?,?,?,?,?,?)
           ON CONFLICT(job) DO UPDATE SET started_at=COALESCE(excluded.started_at, news_jobs.started_at),
             finished_at=excluded.finished_at, status=excluded.status, message=excluded.message, details_json=excluded.details_json""",
        (job, started, None if status == "running" else now_dhaka(), status, message, json.dumps(details or {}, default=str)),
    )
    conn.commit()


# ------------------------------------------------------------------------------------------------------ universe
def universe(conn: sqlite3.Connection, symbols: list[str] | None = None) -> list[str]:
    """The shares to refresh: the given codes, else every active tradable share (no indices or bonds)."""
    if symbols:
        return sorted({s.strip().upper() for s in symbols if s and s.strip()})
    return [t["symbol"] for t in repo.list_tickers(conn, tradable_only=True)]


def due(conn: sqlite3.Connection, symbols: list[str], force: bool = False, hours: float = MIN_REFETCH_HOURS) -> list[str]:
    """Symbols not read successfully within `hours` (never-read first, then oldest)."""
    if force:
        return symbols
    last = {r[0]: r[1] for r in conn.execute("SELECT symbol, last_success FROM company_fetch_log")}
    cutoff = (datetime.now(DHAKA) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    todo = [s for s in symbols if not last.get(s) or last[s] < cutoff]
    return sorted(todo, key=lambda s: last.get(s) or "")


# ---------------------------------------------------------------------------------------------------------- jobs
def _run(job: str, fn, *args, **kwargs) -> dict:
    if not _lock.acquire(blocking=False):
        return {"status": "busy", "message": f"{_state['job']} is already running"}
    _state.update(running=True, job=job, message="starting", progress=None)
    try:
        return fn(*args, **kwargs)
    finally:
        _state.update(running=False, job=None, message="idle", progress=None)
        _lock.release()


def _refresh(conn: sqlite3.Connection, client: DSECompanyClient, symbols: list[str], job: str = "refresh") -> dict:
    started = now_dhaka()
    _job(conn, job, "running", f"{len(symbols)} companies to read", started=started)
    ok, failed, new = 0, {}, 0
    consecutive = 0
    for i, sym in enumerate(symbols, 1):
        _state.update(message=f"{sym} ({i}/{len(symbols)})", progress=[i, len(symbols)])
        try:
            page = client.company(sym)
            res = store_company(conn, page)
            _log_fetch(conn, sym, True, None, res["announcements"])
            ok, new, consecutive = ok + 1, new + res["new_announcements"], 0
        except SourceError as exc:
            failed[sym] = str(exc)
            _log_fetch(conn, sym, False, str(exc)[:300], None)
            consecutive += 1
            if consecutive >= 5 and ok == 0:  # the site is down or blocking us: stop instead of hammering it
                failed["_aborted"] = "five failures in a row; stopped early, the stored data is unchanged"
                break
        except Exception as exc:  # a page we cannot read must not stop the others
            log.exception("company page %s could not be stored", sym)
            failed[sym] = f"{type(exc).__name__}: {exc}"
            _log_fetch(conn, sym, False, failed[sym][:300], None)
    status = "ok" if ok and not failed else ("partial" if ok else ("failed" if failed else "ok"))
    msg = f"{ok} of {len(symbols)} companies read, {new} new announcements" + (f", {len(failed)} failed" if failed else "")
    details = {"requested": len(symbols), "ok": ok, "new_announcements": new, "failed": dict(list(failed.items())[:20])}
    _job(conn, job, status, msg, details)
    if new or ok:
        repo.log_audit(conn, "company_news_refresh", None, {k: v for k, v in details.items() if k != "failed"} | {"failed": len(failed)})
    log.info("company refresh: %s", msg)
    return {"status": status, "message": msg, **details}


def refresh_companies(
    conn: sqlite3.Connection, client: DSECompanyClient, symbols: list[str] | None = None, force: bool = False, job: str = "refresh"
) -> dict:
    """Read the company page of each share in the universe that is due (see `due`)."""
    todo = due(conn, universe(conn, symbols), force)
    if not todo:
        msg = f"every company was read within the last {MIN_REFETCH_HOURS} hours"
        _job(conn, job, "ok", msg, {"requested": 0})
        return {"status": "ok", "message": msg, "requested": 0, "ok": 0, "new_announcements": 0, "failed": {}}
    return _run(job, _refresh, conn, client, todo, job)


def _poll(conn: sqlite3.Connection, client: DSECompanyClient) -> dict:
    started = now_dhaka()
    _job(conn, "poll", "running", "reading the DSE news feed", started=started)
    try:
        items = client.latest_disclosures()
    except SourceError as exc:
        _job(conn, "poll", "failed", f"DSE news feed unreachable: {exc}", started=started)
        log.warning("news poll failed: %s", exc)
        return {"status": "failed", "message": str(exc)}
    res = store_announcements(conn, items)
    known = set(universe(conn))
    follow = sorted({r["symbol"] for r in res["new_items"] if r["event_type"] in FOLLOW_UP_TYPES and r["symbol"] in known})[:POLL_FOLLOW_UP]
    detail = {"seen": res["seen"], "new": res["new"], "follow_up": follow}
    if follow:
        sub = _refresh(conn, client, follow, job="follow_up")
        detail["follow_up_result"] = sub["message"]
    msg = f"{res['new']} new of {res['seen']} disclosures in the feed" + (f"; re-read {', '.join(follow)}" if follow else "")
    _job(conn, "poll", "ok", msg, detail)
    return {"status": "ok", "message": msg, **detail}


def poll_latest(conn: sqlite3.Connection, client: DSECompanyClient) -> dict:
    return _run("poll", _poll, conn, client)


# ------------------------------------------------------------------------------------------------------ status
def status(conn: sqlite3.Connection) -> dict:
    jobs = {}
    for r in conn.execute("SELECT job, started_at, finished_at, status, message, details_json FROM news_jobs"):
        d = dict(r)
        d["details"] = json.loads(d.pop("details_json") or "{}")
        jobs[d["job"]] = d
    n = conn.execute("SELECT COUNT(*), COUNT(DISTINCT symbol), MAX(published_date), MAX(fetched_at) FROM company_news").fetchone()
    fl = conn.execute(
        "SELECT COUNT(*), SUM(status='ok'), SUM(status='failed'), MAX(last_success), MIN(last_success) FROM company_fetch_log"
    ).fetchone()
    by_type = {r[0]: r[1] for r in conn.execute("SELECT event_type, COUNT(*) FROM company_news GROUP BY event_type ORDER BY 2 DESC")}
    failed = [
        dict(r)
        for r in conn.execute("SELECT symbol, last_attempt, message FROM company_fetch_log WHERE status='failed' ORDER BY symbol LIMIT 50")
    ]
    return {
        "news_items": n[0],
        "news_symbols": n[1],
        "latest_news_date": n[2],
        "last_news_stored_at": n[3],
        "companies_read": fl[1] or 0,
        "companies_failed": fl[2] or 0,
        "last_company_read_at": fl[3],
        "oldest_company_read_at": fl[4],
        "universe": len(universe(conn)),
        "by_event_type": by_type,
        "failed": failed,
        "jobs": jobs,
        "running": state(),
    }


def symbol_freshness(conn: sqlite3.Connection, symbol: str) -> dict | None:
    r = conn.execute("SELECT last_attempt, last_success, status, message FROM company_fetch_log WHERE symbol=?", (symbol,)).fetchone()
    return dict(r) if r else None
