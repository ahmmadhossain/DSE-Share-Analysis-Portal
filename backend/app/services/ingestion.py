"""Getting price data in: CSV upload (generic or DSE format) and the optional StockChartBD API.
The bulk historical import lives in dse_csv.py and the daily DSE updater in updater.py."""

from __future__ import annotations

import io
import re
import sqlite3

import pandas as pd

from dse_core.config import SYMBOL_PATTERN
from dse_core.db import repository as repo
from dse_core.db.validation import Bar

REQUIRED = ["symbol", "date", "open", "high", "low", "close", "volume"]
SYMBOL_RE = re.compile(SYMBOL_PATTERN)
MAX_ROWS = 200_000


def _run(conn: sqlite3.Connection, kind: str) -> int:
    run_id = conn.execute("INSERT INTO ingest_runs (kind) VALUES (?)", (kind,)).lastrowid
    conn.commit()
    return run_id


def _finish(conn: sqlite3.Connection, run_id: int, status: str, written: int, rejected: int, message: str) -> None:
    conn.execute(
        "UPDATE ingest_runs SET finished_at=datetime('now'), status=?, rows_written=?, rows_rejected=?, message=? WHERE id=?",
        (status, written, rejected, message, run_id),
    )
    conn.commit()


def import_csv(conn: sqlite3.Connection, text: str) -> dict:
    """CSV columns: symbol,date,open,high,low,close,volume (+ optional name,sector). Daily bars.
    A file in the DSE layout (Date,Scrip,Open,High,Low,Close,Volume) is cleaned like dse_data.csv."""
    try:
        df = pd.read_csv(io.StringIO(text))
    except Exception as exc:  # malformed CSV
        raise ValueError(f"could not parse CSV: {exc}") from exc
    if "scrip" in [str(c).strip().lower() for c in df.columns]:
        from .dse_csv import clean_frame, import_frame

        if len(df) > MAX_ROWS:
            raise ValueError(f"too many rows ({len(df)}); limit is {MAX_ROWS}. Use scripts/import_dse_csv.py for the full history.")
        run_id = _run(conn, "csv")
        clean, report = clean_frame(df)
        written = import_frame(conn, clean, source="csv")
        _finish(conn, run_id, "ok", written, report["rows_in"] - report["rows_out"], f"{report['symbols']} symbols (DSE layout)")
        return {
            "run_id": run_id,
            "symbols": report["symbols"],
            "rows_written": written,
            "rows_rejected": report["rows_in"] - report["rows_out"],
        }
    df.columns = [str(c).strip().lower() for c in df.columns]
    missing = [c for c in REQUIRED if c not in df.columns]
    if missing:
        raise ValueError(f"missing required columns: {missing}")
    if len(df) == 0:
        raise ValueError("CSV has no rows")
    if len(df) > MAX_ROWS:
        raise ValueError(f"too many rows ({len(df)}); limit is {MAX_ROWS}")

    run_id = _run(conn, "csv")
    df["symbol"] = df["symbol"].astype(str).str.strip().str.upper()
    df["dt"] = pd.to_datetime(df["date"], errors="coerce")
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    bad_mask = df["dt"].isna() | df[["open", "high", "low", "close", "volume"]].isna().any(axis=1) | ~df["symbol"].str.match(SYMBOL_RE)
    parse_rejected = int(bad_mask.sum())
    good = df[~bad_mask]
    written = rejected = 0
    for sym, g in good.groupby("symbol"):
        name = g["name"].iloc[0] if "name" in g.columns and pd.notna(g["name"].iloc[0]) else None
        sector = g["sector"].iloc[0] if "sector" in g.columns and pd.notna(g["sector"].iloc[0]) else None
        repo.upsert_ticker(conn, sym, name, sector)
        w, r = repo.upsert_ohlcv(
            conn,
            [
                Bar(
                    sym,
                    "D",
                    row.dt.strftime("%Y-%m-%d"),
                    float(row.open),
                    float(row.high),
                    float(row.low),
                    float(row.close),
                    float(row.volume),
                    "csv",
                )
                for row in g.itertuples()
            ],
        )
        written, rejected = written + w, rejected + r
    rejected += parse_rejected
    _finish(conn, run_id, "ok", written, rejected, f"{good['symbol'].nunique()} symbols")
    return {"run_id": run_id, "symbols": int(good["symbol"].nunique()), "rows_written": written, "rows_rejected": rejected}


def sync_symbols(conn: sqlite3.Connection, client, symbols: list[str], limit: int = 500) -> dict:
    """Pull daily history from the API for each symbol. One bad symbol never aborts the rest."""
    from .stockchartbd import RateLimited, SourceError

    run_id = _run(conn, "api")
    written = rejected = 0
    results = []
    for sym in symbols:
        try:
            bars = client.fetch_history(sym, limit)
        except RateLimited as exc:
            results.append({"symbol": sym, "status": "rate_limited", "detail": str(exc)})
            break  # no point trying further symbols
        except SourceError as exc:
            repo.log_audit(conn, "sync_failed", sym, {"error": str(exc)})
            results.append({"symbol": sym, "status": "error", "detail": str(exc)})
            continue
        repo.upsert_ticker(conn, sym)
        w, r = repo.upsert_ohlcv(conn, bars)
        written, rejected = written + w, rejected + r
        results.append({"symbol": sym, "status": "ok", "rows_written": w, "rows_rejected": r})
    ok = any(x["status"] == "ok" for x in results)
    _finish(
        conn, run_id, "ok" if ok else "failed", written, rejected, f"{sum(x['status'] == 'ok' for x in results)}/{len(symbols)} symbols"
    )
    return {"run_id": run_id, "rows_written": written, "rows_rejected": rejected, "results": results}
