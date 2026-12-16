"""Client for the Dhaka Stock Exchange website's own JSON endpoints (www.dse.com.bd, launched 2026).

The old dsebd.org `day_end_archive.php` page that most scrapers used now answers "410 Gone". The new site's
"Data Archives > Day End Archive" page loads its table from:

  GET /api/live/data-archive/day-end?from=YYYY-MM-DD&to=YYYY-MM-DD[&inst=CODE]&page=N
      -> {"rows": [{"date","tradingCode","ltp","high","low","openp","closep","ycp","trade","value","volume"}, ...],
          "page": N, "pageSize": 500, "total": T}          (newest date first; covers roughly the last two years)
  GET /api/live/snapshot
      -> {"prices": {"cols": ["code",...,"category","board","sector","assetType"], "rows": [[...], ...]}, "market": {...}}

Both were verified in a browser on 2026-12-09. Days on which a share did not trade come back with
open/high/low = 0 and volume = 0; those rows are skipped. Requests are spaced out (REQUEST_GAP_S) to stay polite."""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, timedelta

log = logging.getLogger("backend.dse_archive")
SOURCE = "dse"
SECTOR_NAMES = {
    "MutFund": "Mutual Funds",
    "CorpBond": "Corporate Bond",
    "PharmaChem": "Pharmaceuticals & Chemicals",
    "Misc": "Miscellaneous",
    "FoodAllied": "Food & Allied",
    "FuelPower": "Fuel & Power",
    "Financial In": "Financial Institutions",
    "TravelLeisur": "Travel & Leisure",
    "PaperPrint": "Paper & Printing",
    "Telecom": "Telecommunication",
    "ServRealEst": "Services & Real Estate",
    "Ceramic": "Ceramics",
    "TBond": "Treasury Bond",
}


class SourceError(RuntimeError):
    pass


@dataclass(frozen=True)
class DayEndRow:
    symbol: str
    date: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    value_mn: float | None
    trades: int | None
    ycp: float | None


def _num(x) -> float | None:
    if x is None or x == "":
        return None
    try:
        return float(str(x).replace(",", ""))
    except ValueError:
        return None


def parse_day_end(payload: dict) -> tuple[list[DayEndRow], int, int, int]:
    """Return (traded rows, skipped no-trade rows, page, total). Raises SourceError on an unexpected shape."""
    if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list):
        raise SourceError(f"unexpected day-end response (keys: {sorted(payload) if isinstance(payload, dict) else type(payload).__name__})")
    out, skipped = [], 0
    for r in payload["rows"]:
        try:
            sym = str(r["tradingCode"]).strip().upper()
            d = str(r["date"])[:10]
            date.fromisoformat(d)
        except (KeyError, ValueError) as exc:
            raise SourceError(f"row without tradingCode/date: {r}") from exc
        o, h, lo, c, v = (_num(r.get(k)) for k in ("openp", "high", "low", "closep", "volume"))
        if not c or not v or not o or not h or not lo or min(o, h, lo, c) <= 0:
            skipped += 1  # no trade that day (DSE reports zeros)
            continue
        hi_, lo_ = max(o, h, lo, c), min(o, h, lo, c)  # defensive: keep OHLC consistent
        trades = _num(r.get("trade"))
        out.append(
            DayEndRow(sym, d, o, hi_, lo_, c, v, _num(r.get("value")), int(trades) if trades is not None else None, _num(r.get("ycp")))
        )
    return out, skipped, int(payload.get("page") or 1), int(payload.get("total") or len(payload["rows"]))


def parse_snapshot(payload: dict) -> dict[str, dict]:
    """code -> {sector, category, board, asset_type} from the live snapshot."""
    try:
        cols, rows = payload["prices"]["cols"], payload["prices"]["rows"]
    except (KeyError, TypeError) as exc:
        raise SourceError("unexpected snapshot response (no prices.cols/rows)") from exc
    ix = {c: i for i, c in enumerate(cols)}
    need = ("code", "sector", "category", "assetType")
    if any(k not in ix for k in need):
        raise SourceError(f"snapshot columns changed: {cols}")
    meta = {}
    for r in rows:
        sec = r[ix["sector"]]
        meta[str(r[ix["code"]]).strip().upper()] = {
            "sector": SECTOR_NAMES.get(sec, sec) or None,
            "category": r[ix["category"]] or None,
            "board": r[ix["board"]] if "board" in ix else None,
            "asset_type": r[ix["assetType"]] or None,
        }
    return meta


def month_windows(start: date, end: date, days: int = 31):
    """Split [start, end] into windows so no single query pages through too many rows."""
    cur = start
    while cur <= end:
        stop = min(cur + timedelta(days=days - 1), end)
        yield cur, stop
        cur = stop + timedelta(days=1)


class DSEArchiveClient:
    REQUEST_GAP_S = 0.6

    def __init__(self, base_url: str = "https://www.dse.com.bd", timeout: float = 30.0, retries: int = 3):
        self.base, self.timeout, self.retries = base_url.rstrip("/"), timeout, retries
        self._last = 0.0

    def _get_json(self, path: str, params: dict | None = None):
        url = f"{self.base}{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
        headers = {
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (compatible; dse-signal-portal/2.0)",
            "Referer": f"{self.base}/data-archives",
        }
        err = None
        for attempt in range(1, self.retries + 1):
            wait = self.REQUEST_GAP_S - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=self.timeout) as resp:  # nosec B310
                    return json.loads(resp.read())
            except urllib.error.HTTPError as exc:
                err = f"HTTP {exc.code} for {url}"
                if exc.code in (400, 401, 403, 404, 410):
                    break  # not transient
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                err = f"{type(exc).__name__}: {exc} for {url}"
            time.sleep(2 * attempt)
        raise SourceError(err or f"request failed: {url}")

    def day_end(self, start: date, end: date, instrument: str | None = None, progress=None) -> tuple[list[DayEndRow], int]:
        """All traded rows in [start, end] (all instruments unless `instrument`). Returns (rows, skipped_no_trade)."""
        rows, skipped = [], 0
        for a, b in month_windows(start, end):
            page = 1
            while True:
                params = {"from": a.isoformat(), "to": b.isoformat(), "page": page}
                if instrument:
                    params["inst"] = instrument
                got, sk, _, total = parse_day_end(self._get_json("/api/live/data-archive/day-end", params))
                rows += got
                skipped += sk
                page_size = 500
                if progress:
                    progress(f"{a}..{b} page {page}/{max(1, -(-total // page_size))}")
                if page * page_size >= total or (not got and not sk):
                    break
                page += 1
        return rows, skipped

    def instrument_meta(self) -> dict[str, dict]:
        return parse_snapshot(self._get_json("/api/live/snapshot"))
