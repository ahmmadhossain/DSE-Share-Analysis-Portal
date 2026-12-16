"""Bulk import of the historical DSE daily file (dse_data.csv: Date,Scrip,Open,High,Low,Close,Volume).

Quirks handled (found by profiling the 1.38 M-row file, 2000-01-01 .. 2025-02-26, 464 codes):
  * prices are back-adjusted for corporate actions, so they carry float noise (12.6745391874985): rounded to 4 dp
  * a few adjusted bars are zero or negative (CONTININS, PHOENIXFIN, ...): dropped
  * ~1.5k bars have High below max(Open, Close) or Low above min(Open, Close): repaired to the true max/min
  * zero-volume bars (no trades that day) are dropped for shares, kept for indices
  * market indices are in the file as 00DSEX, 00DS30, 00DSES, 00DSMEX; treasury bonds as TB..Y....:
    stored, but tagged so they are never scanned for trading signals
  * codes may contain parentheses, e.g. AMCL(PRAN)
The import is idempotent (upsert on symbol+timeframe+date) and runs in well under a minute. Corporate actions the DSE updater
recorded later (price_adjustments) are re-applied, so a re-import never undoes the back-adjustment of older bars."""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import time
from pathlib import Path

import numpy as np
import pandas as pd

from dse_core.config import SYMBOL_PATTERN
from dse_core.db import repository as repo
from dse_core.instruments import INDEX_CODES, classify
from dse_core.memory import release_memory

log = logging.getLogger("backend.dse_csv")
SOURCE = "dse_csv"
COLUMN_ALIASES = {
    "date": "date",
    "scrip": "symbol",
    "symbol": "symbol",
    "trading_code": "symbol",
    "code": "symbol",
    "open": "open",
    "high": "high",
    "low": "low",
    "close": "close",
    "volume": "volume",
}
PRICE_COLS = ["open", "high", "low", "close"]
CHUNK = 50_000


def clean_frame(raw: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Return (clean daily bars, report). Pure function so it can be unit-tested without a database."""
    df = raw.rename(columns={c: COLUMN_ALIASES.get(str(c).strip().lower(), str(c).strip().lower()) for c in raw.columns})
    missing = [c for c in ("date", "symbol", *PRICE_COLS, "volume") if c not in df.columns]
    if missing:
        raise ValueError(f"missing required columns: {missing} (expected Date,Scrip,Open,High,Low,Close,Volume)")
    report = {"rows_in": int(len(df))}
    df = df[["date", "symbol", *PRICE_COLS, "volume"]].copy()
    df["symbol"] = df["symbol"].astype(str).str.strip().str.upper()
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    for c in (*PRICE_COLS, "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")

    bad_parse = df["date"].isna() | df[PRICE_COLS + ["volume"]].isna().any(axis=1) | ~df["symbol"].str.match(SYMBOL_PATTERN)
    report["dropped_unparsable"] = int(bad_parse.sum())
    df = df[~bad_parse]

    nonpos = (df[PRICE_COLS] <= 0).any(axis=1) | (df["volume"] < 0)
    report["dropped_non_positive"] = int(nonpos.sum())
    df = df[~nonpos]

    is_index = df["symbol"].isin(INDEX_CODES)
    no_trade = (df["volume"] == 0) & ~is_index
    report["dropped_zero_volume"] = int(no_trade.sum())
    df = df[~no_trade]

    df[PRICE_COLS] = df[PRICE_COLS].round(4)
    hi, lo = df[PRICE_COLS].max(axis=1), df[PRICE_COLS].min(axis=1)
    report["repaired_high_low"] = int(((df["high"] < hi) | (df["low"] > lo)).sum())
    df["high"], df["low"] = hi, lo

    before = len(df)
    df["date"] = df["date"].dt.strftime("%Y-%m-%d")
    df = df.drop_duplicates(["symbol", "date"], keep="last").sort_values(["symbol", "date"])
    report["dropped_duplicates"] = before - len(df)
    report["rows_out"] = int(len(df))
    report["symbols"] = int(df["symbol"].nunique())
    report["date_from"], report["date_to"] = (df["date"].min(), df["date"].max()) if len(df) else (None, None)
    return df.reset_index(drop=True), report


def apply_stored_adjustments(conn: sqlite3.Connection, df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Scale bars dated before each recorded corporate action (price_adjustments, written by the DSE updater) so that a
    re-import of the raw file keeps the history back-adjusted instead of reopening the bonus/rights gaps.
    Returns (frame, number of bars scaled). Same rule as updater._factor: every ratio with ex_date > bar date applies."""
    adjs = conn.execute("SELECT symbol, ex_date, ratio FROM price_adjustments").fetchall()
    if not adjs or df.empty:
        return df, 0
    rows_of = df.groupby("symbol").indices  # symbol -> positions, so each lookup is cheap
    dates = df["date"].to_numpy()
    factor = np.ones(len(df))
    for sym, ex_date, ratio in adjs:
        pos = rows_of.get(sym)
        if pos is not None:
            factor[pos[dates[pos] < ex_date]] *= ratio
    factor = pd.Series(factor, index=df.index)
    hit = factor != 1.0
    if hit.any():
        df = df.copy()
        df.loc[hit, PRICE_COLS] = df.loc[hit, PRICE_COLS].mul(factor[hit], axis=0).round(4)
        df.loc[hit, "volume"] = (df.loc[hit, "volume"] / factor[hit]).round()
    return df, int(hit.sum())


def import_frame(conn: sqlite3.Connection, df: pd.DataFrame, source: str = SOURCE) -> int:
    df, _ = apply_stored_adjustments(conn, df)
    for sym in df["symbol"].unique():
        m = classify(sym)
        repo.upsert_ticker_meta(conn, sym, m["sector"], m["category"], m["asset_type"], m["name"])
    written = 0
    cols = ["symbol", "date", "open", "high", "low", "close", "volume"]
    for start in range(0, len(df), CHUNK):
        part = df.iloc[start : start + CHUNK][cols]
        rows = [
            (s, d, float(o), float(h), float(lo), float(c), float(v), None, None, source)
            for s, d, o, h, lo, c, v in part.itertuples(index=False, name=None)
        ]
        written += repo.bulk_upsert_daily(conn, rows, commit=False)
    # Weekly/Monthly bars derived from the old Daily history are stale now; analysis rebuilds them on the next request.
    conn.executemany("DELETE FROM ohlcv WHERE symbol=? AND source='derived'", [(s,) for s in df["symbol"].unique()])
    conn.commit()
    return written


READ_CHUNK_ROWS = 200_000  # rows parsed at a time: keeps a 1.38 M-row import well under 100 MB of RAM


def _merge_report(total: dict, part: dict) -> None:
    """Add one chunk's clean_frame report into the running total."""
    for k, v in part.items():
        if k in ("date_from", "date_to"):
            vals = [x for x in (total.get(k), v) if x]
            total[k] = (min(vals) if k == "date_from" else max(vals)) if vals else None
        elif k != "symbols":
            total[k] = total.get(k, 0) + v


# Largest CSV an uploaded or downloaded .gz/.zip may unpack to. The archive itself is capped by MAX_UPLOAD_BYTES, but a
# small archive can expand to many gigabytes (a "zip bomb") and fill the disk; the full dse_data.csv is ~90 MB.
MAX_UNPACKED_BYTES = int(os.getenv("MAX_UNPACKED_BYTES", str(1_000_000_000)))


def _copy_capped(src, out: Path, limit: int) -> None:
    size = 0
    try:
        with open(out, "wb") as dst:
            while chunk := src.read(1 << 20):
                size += len(chunk)
                if size > limit:
                    raise ValueError(f"the archive unpacks to more than {limit:,} bytes (MAX_UNPACKED_BYTES)")
                dst.write(chunk)
    except BaseException:
        out.unlink(missing_ok=True)
        raise


def decompress_if_needed(path: str | Path, max_bytes: int | None = None) -> Path:
    """If `path` is a .gz or .zip archive (detected by its first bytes), stream the CSV inside to a sibling file
    and return that path; otherwise return `path` unchanged. Never loads the file into memory, and stops with
    ValueError once the unpacked file passes `max_bytes` (default MAX_UNPACKED_BYTES)."""
    import gzip
    import zipfile

    limit = MAX_UNPACKED_BYTES if max_bytes is None else max_bytes
    path = Path(path)
    with open(path, "rb") as fh:
        magic = fh.read(4)
    if magic[:2] == b"\x1f\x8b":
        out = path.with_name(path.name + ".unpacked.csv")
        with gzip.open(path, "rb") as src:
            _copy_capped(src, out, limit)
        return out
    if magic == b"PK\x03\x04":
        out = path.with_name(path.name + ".unpacked.csv")
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith(".csv")] or zf.namelist()
            if not names:
                raise ValueError("the zip file is empty")
            if zf.getinfo(names[0]).file_size > limit:
                raise ValueError(f"the archive unpacks to more than {limit:,} bytes (MAX_UNPACKED_BYTES)")
            with zf.open(names[0]) as src:
                _copy_capped(src, out, limit)
        return out
    return path


def import_dse_csv(conn: sqlite3.Connection, path: str | Path, label: str | None = None) -> dict:
    """Clean and load the historical CSV, remove synthetic demo data, and record an ingest run.
    `label` names the file in logs and the audit trail (an uploaded file is stored under a temp name).
    The file is read in chunks of READ_CHUNK_ROWS rows, so memory stays small even on a 512 MB host;
    .csv.gz and .zip files are accepted too."""
    from .updater import purge_demo_data, refresh_activity  # local import: updater imports this module's SOURCE

    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"CSV not found: {path}")
    name = label or path.name
    t0 = time.perf_counter()
    run_id = conn.execute("INSERT INTO ingest_runs (kind, message) VALUES ('csv', ?)", (f"bulk import {name}",)).lastrowid
    conn.commit()
    csv_path = path
    try:
        csv_path = decompress_if_needed(path)
        removed = purge_demo_data(conn)
        report: dict = {}
        symbols: set[str] = set()
        written = 0
        for raw in pd.read_csv(csv_path, dtype={"Scrip": str}, chunksize=READ_CHUNK_ROWS):
            df, part = clean_frame(raw)
            symbols.update(df["symbol"].unique())
            _merge_report(report, part)
            written += import_frame(conn, df)
            del raw, df
        if not report:
            raise ValueError("the file has no data rows")
        report["symbols"] = len(symbols)
        refresh_activity(conn)
    except Exception as exc:
        conn.execute("UPDATE ingest_runs SET finished_at=datetime('now'), status='failed', message=? WHERE id=?", (str(exc)[:500], run_id))
        conn.commit()
        raise
    finally:
        if csv_path != path:
            Path(csv_path).unlink(missing_ok=True)
        release_memory()
    report.update(
        {
            "run_id": run_id,
            "rows_written": written,
            "demo_rows_removed": removed,
            "seconds": round(time.perf_counter() - t0, 1),
            "file": name,
        }
    )
    rejected = report["rows_in"] - report["rows_out"]
    report["rows_rejected"] = rejected
    conn.execute(
        "UPDATE ingest_runs SET finished_at=datetime('now'), status='ok', rows_written=?, rows_rejected=?, message=? WHERE id=?",
        (written, rejected, f"{name}: {report['symbols']} symbols {report['date_from']}..{report['date_to']}", run_id),
    )
    repo.log_audit(conn, "csv_bulk_import", name, report)
    log.info("imported %s: %s", name, report)
    return report


def download_to(url: str, dest: str | Path, max_bytes: int, allow_private: bool = False) -> int:
    """Stream `url` to `dest` in 1 MiB chunks. Returns the byte count. https only, and (unless allow_private) only
    hosts on public addresses, redirects included (see safe_fetch: the URL may come from an API caller)."""
    from .safe_fetch import open_url

    size = 0
    with open_url(url, timeout=120, allow_private=allow_private) as r, open(dest, "wb") as out:
        while chunk := r.read(1 << 20):
            size += len(chunk)
            if size > max_bytes:
                raise ValueError(f"download larger than {max_bytes:,} bytes")
            out.write(chunk)
    return size


def has_real_data(conn: sqlite3.Connection) -> bool:
    """True once the historical CSV has been imported. Rows fetched from other sources (for example recent days
    from www.dse.com.bd in an older database) do not count, so the full history is still loaded on start-up."""
    return conn.execute("SELECT 1 FROM ohlcv WHERE timeframe='D' AND source=? LIMIT 1", (SOURCE,)).fetchone() is not None


def looks_like_dse_csv(header_line: str) -> bool:
    return bool(re.search(r"\bscrip\b", header_line, re.I))
