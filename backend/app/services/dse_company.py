"""Company news, disclosures and financial data from the public pages of www.dse.com.bd.

The 2026 DSE site is a Next.js app that embeds each page's data in the HTML it serves (the `self.__next_f.push(...)`
script chunks), so no browser and no private endpoint is needed:

  GET /company/{CODE}   one request per share; holds the snapshot (price, EPS, NAV, P/E, dividend yield, ...),
                        `recentAnnouncements` (about two years of the company's disclosures), `dividendHistory`,
                        `multiYearFinancials` (audited EPS, NAV, profit, P/E per year) and `interimFinancials` (quarters).
                        The ?tab=financials / announcements / dividends views are the same page.
  GET /news             the 50 newest disclosures of the whole market (with time of day); polled to catch news early.

robots.txt (checked 2026-12-16) allows both; only /admin and /api are disallowed. Requests are spaced REQUEST_GAP_S
apart, sent with gzip and a plain User-Agent, and retried only on transient errors.

Everything that is parsed from free text (record date, dividend %, EPS, NAV) and the sentiment score is a simple,
transparent pattern / keyword match, labelled as such wherever it is shown."""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime

from .dse_archive import SourceError

log = logging.getLogger("backend.dse_company")
SOURCE = "dse"
_PUSH = re.compile(r'self\.__next_f\.push\(\[\d+,("(?:[^"\\]|\\.)*")\]\)')
_DECODER = json.JSONDecoder()

# ------------------------------------------------------------------------------------------- event classification
EVENT_TYPES = {
    "earnings": "Earnings (quarterly / annual results)",
    "dividend": "Dividend declaration",
    "corporate_action": "Record date, spot, suspension, disbursement",
    "agm": "AGM / EGM",
    "board_meeting": "Board meeting schedule",
    "rating": "Credit rating",
    "price_sensitive": "Other price-sensitive news",
    "notice": "Other notice",
}
_RULES = [  # (event_type, pattern on the title), first match wins
    ("notice", r"\b(daily|weekly) nav\b|^DSE NEWS"),  # mutual-fund NAV and exchange bulletins: routine
    ("earnings", r"financials|\bEPS\b|financial statements|un-?audited|audited"),
    ("dividend", r"dividend declaration|declares? .*dividend|recommended .*dividend|no dividend"),
    ("board_meeting", r"board meeting"),
    ("rating", r"rating"),
    ("agm", r"\bAGM\b|\bEGM\b|annual general meeting"),
    ("corporate_action", r"record date|spot|suspension|resumption|disbursement|credit of bonus|bonus share|right"),
]


def classify(title: str, category: str | None, body: str = "") -> str:
    t = title or ""
    for etype, pat in _RULES:
        if re.search(pat, t, re.I):
            return etype
    cat = (category or "").lower()
    if cat == "financials":
        return "earnings"
    if cat == "dividend":
        return "dividend" if re.search(r"recommended|declared", body or "", re.I) else "corporate_action"
    if cat == "rating":
        return "rating"
    if "agm" in cat:
        return "agm"
    if "price" in cat:
        return "price_sensitive"
    return "notice"


# ----------------------------------------------------------------------------- facts pulled from the text (regex)
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_NUM = r"\(?-?[\d,]*\.?\d+\)?"


def _amount(s: str | None) -> float | None:
    """'0.25' -> 0.25, '(0.25)' -> -0.25 (DSE writes losses in brackets)."""
    if not s:
        return None
    neg = s.strip().startswith("(") or s.strip().startswith("-")
    try:
        v = float(s.strip("()- ").replace(",", ""))
    except ValueError:
        return None
    return -v if neg else v


def _parse_day(text: str) -> str | None:
    """dd.mm.yyyy, dd-mm-yyyy, dd/mm/yyyy, dd-Mon-yyyy, 'Month dd, yyyy' or 'dd Month yyyy' -> ISO date."""
    text = text.strip()
    m = re.match(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", text)
    if m:
        d, mo, y = map(int, m.groups())
    else:
        m = re.match(r"(\d{1,2})[\s-]+([A-Za-z]{3})[A-Za-z]*[\s,-]+(\d{4})", text)
        if m:
            d, mo, y = int(m.group(1)), _MONTHS.get(m.group(2).lower()), int(m.group(3))
        else:
            m = re.match(r"([A-Za-z]{3})[A-Za-z]*\s+(\d{1,2}),?\s+(\d{4})", text)
            if not m:
                return None
            mo, d, y = _MONTHS.get(m.group(1).lower()), int(m.group(2)), int(m.group(3))
    try:
        return date(y, mo, d).isoformat() if mo else None
    except ValueError:
        return None


_DAY = r"(\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{1,2}[\s-][A-Za-z]{3,9}[\s,-]+\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})"


def extract_facts(title: str, body: str) -> dict:
    """Record date, cash/stock dividend %, EPS (this period and the comparable one) and NAV per share, when written."""
    text = f"{title}. {body or ''}"
    out: dict = {"record_date": None, "cash_dividend_pct": None, "stock_dividend_pct": None, "eps": None, "eps_prev": None, "nav": None}
    m = re.search(r"record date\s*(?:is|:|i\.e\.,?|on|will be)?\s*:?\s*" + _DAY, text, re.I)
    if m:
        out["record_date"] = _parse_day(m.group(1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:final\s+|interim\s+)?cash", text, re.I)
    if m:
        out["cash_dividend_pct"] = float(m.group(1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:final\s+|interim\s+)?(?:stock|bonus)", text, re.I)
    if m:
        out["stock_dividend_pct"] = float(m.group(1))
    if re.search(r"\bno dividend\b", text, re.I):
        out["cash_dividend_pct"], out["stock_dividend_pct"] = 0.0, 0.0
    m = re.search(rf"EPS (?:was|of)\s*Tk\.?\s*({_NUM}).{{0,160}}?as against Tk\.?\s*({_NUM})", text, re.I | re.S)
    if m:
        out["eps"], out["eps_prev"] = _amount(m.group(1)), _amount(m.group(2))
    else:
        m = re.search(rf"EPS (?:was|of)\s*Tk\.?\s*({_NUM})", text, re.I)
        if m:
            out["eps"] = _amount(m.group(1))
    m = re.search(rf"NAV per share (?:was|of)\s*Tk\.?\s*({_NUM})", text, re.I)
    if m:
        out["nav"] = _amount(m.group(1))
    return out


# --------------------------------------------------------------------------------- keyword sentiment (transparent)
POSITIVE_TERMS = (
    "increase", "increased", "higher", "growth", "profit", "recommended", "approved", "approval", "consent", "affirmed",
    "upgrade", "upgraded", "stable outlook", "positive outlook", "bonus", "cash dividend", "stock dividend", "expansion",
    "new product", "contract", "award", "acquire", "acquisition", "commercial operation",
)  # fmt: skip
NEGATIVE_TERMS = (
    "decrease", "decreased", "lower", "decline", "loss", "losses", "negative", "no dividend", "suspended", "suspension",
    "penalty", "fine", "fined", "default", "defaulter", "downgrade", "downgraded", "negative outlook", "fire", "shutdown",
    "closure", "z category", "delisting", "qualified opinion", "litigation", "not obtained", "cancel", "cancelled",
)  # fmt: skip
ROUTINE = ("corporate_action", "agm", "board_meeting", "notice")  # mostly procedural: words like "suspension" are not news


def sentiment(title: str, body: str, event_type: str, facts: dict) -> tuple[float, str]:
    """Score in [-1, 1] and a label. Keyword counts, except: earnings use the sign of the EPS change, a dividend
    declaration counts as positive unless it is 'no dividend', and routine notices stay neutral."""
    eps, prev = facts.get("eps"), facts.get("eps_prev")
    if event_type == "earnings" and eps is not None and prev is not None:
        if prev == 0:
            score = 1.0 if eps > 0 else (-1.0 if eps < 0 else 0.0)
        else:
            score = max(-1.0, min(1.0, (eps - prev) / abs(prev)))
    elif event_type == "dividend":
        none = facts.get("cash_dividend_pct") == 0 and facts.get("stock_dividend_pct") == 0
        score = -0.5 if none else 0.5
    elif event_type in ROUTINE:
        score = 0.0
    else:
        text = f" {title} {body} ".lower()
        pos = sum(text.count(f" {w}") for w in POSITIVE_TERMS)
        neg = sum(text.count(f" {w}") for w in NEGATIVE_TERMS)
        score = 0.0 if pos + neg == 0 else (pos - neg) / (pos + neg)
    score = round(score, 3)
    return score, ("positive" if score >= 0.2 else "negative" if score <= -0.2 else "neutral")


# ----------------------------------------------------------------------------------------------------- parsing
@dataclass
class Announcement:
    symbol: str
    published_date: str
    title: str
    body: str
    category: str | None = None
    published_time: str | None = None
    source_id: str | None = None

    @property
    def key(self) -> str:
        raw = f"{self.symbol}|{self.published_date}|{self.title.strip().lower()}|{(self.body or '').strip().lower()[:400]}"
        return hashlib.sha1(raw.encode("utf-8"), usedforsecurity=False).hexdigest()[:20]  # de-duplication key only

    def record(self) -> dict:
        etype = classify(self.title, self.category, self.body)
        facts = extract_facts(self.title, self.body)
        score, label = sentiment(self.title, self.body, etype, facts)
        return {
            "id": self.key,
            "source_id": self.source_id,
            "symbol": self.symbol,
            "published_date": self.published_date,
            "published_time": self.published_time,
            "category": self.category,
            "event_type": etype,
            "title": self.title,
            "body": self.body,
            **facts,
            "sentiment": score,
            "sentiment_label": label,
        }


@dataclass
class CompanyPage:
    symbol: str
    profile: dict
    announcements: list[Announcement] = field(default_factory=list)
    annual: list[dict] = field(default_factory=list)
    dividends: list[dict] = field(default_factory=list)
    interim: dict | None = None


def rsc_payload(html: str) -> str:
    """The page data the Next.js server streamed into the HTML."""
    parts = [json.loads(m.group(1)) for m in _PUSH.finditer(html)]
    if not parts:
        raise SourceError("page has no embedded data (layout changed?)")
    return "".join(parts)


def _value_after(payload: str, key: str):
    m = re.search(rf'"{re.escape(key)}":\s*', payload)
    if not m:
        return None
    try:
        return _DECODER.raw_decode(payload, m.end())[0]
    except ValueError:
        return None


def _clean(v):
    if isinstance(v, str) and v.startswith("$undefined"):
        return None
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_clean(x) for x in v]
    return v


def _num(v) -> float | None:
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return None


def _iso(day: str | None) -> str | None:
    if not day:
        return None
    for fmt in ("%d %b %Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(day.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _strip_code(title: str, code: str) -> str:
    """'BDCOM: Q1 Financials' -> 'Q1 Financials' (the market feed prefixes the code, the company page does not)."""
    t = (title or "").strip()
    return t[len(code) + 1 :].strip() if code and t.upper().startswith(code.upper() + ":") else t


def parse_company(html: str, symbol: str) -> CompanyPage:
    payload = rsc_payload(html)
    m = re.search(r'\{"code":\s*"' + re.escape(symbol) + r'",\s*"name"', payload)
    if not m:
        raise SourceError(f"no company data for {symbol} on its DSE page")
    try:
        snap = _clean(_DECODER.raw_decode(payload, m.start())[0])
    except ValueError as exc:
        raise SourceError(f"company data for {symbol} could not be read: {exc}") from exc
    profile = {
        "name": snap.get("name"),
        "sector": snap.get("sector"),
        "category": snap.get("category"),
        "board": snap.get("board"),
        "year_end": snap.get("yearEnd"),
        "face_value": _num(snap.get("faceValue")),
        "paid_up_capital": _num(snap.get("paidUpCapital")),
        "market_cap": _num(snap.get("marketCap")),
        "price": _num(snap.get("price")),
        "eps": _num(snap.get("eps")),
        "nav": _num(snap.get("nav") if snap.get("nav") is not None else snap.get("bookValue")),
        "pe": _num(snap.get("pe")),
        "dividend_yield": _num(snap.get("dividendYield")),
        "free_float": _num(snap.get("freeFloat")),
        "week_high52": _num(snap.get("weekHigh52")),
        "week_low52": _num(snap.get("weekLow52")),
        "agm_date": _parse_day(snap["agmDate"]) if snap.get("agmDate") else None,
        "listing_year": snap.get("listingYear"),
        "as_of": snap.get("asOfDate") or (snap.get("lastPriceUpdate") or "")[:10] or None,
        "share_pattern": snap.get("sharePattern"),
    }
    annual = []
    for r in snap.get("multiYearFinancials") or []:
        if not isinstance(r, dict) or not r.get("year"):
            continue
        annual.append(
            {
                "year": int(r["year"]),
                "eps": _num(r.get("epsBasic") if r.get("epsBasic") is not None else r.get("epsContBasicOriginal")),
                "eps_restated": _num(r.get("epsContBasicRestated") or r.get("epsBasicRestated")),
                "nav": _num(r.get("nav")),
                "profit_mn": _num(r.get("profit") if r.get("profit") is not None else r.get("profitForYear")),
                "pe": _num(r.get("pe")),
                "dividend_text": r.get("dividendPct"),
                "dividend_yield": _num(r.get("dividendYield")),
            }
        )
    dividends = [
        {
            "year": int(r["year"]),
            "cash_pct": _num(r.get("cash")),
            "stock_pct": _num(r.get("stock")),
            "yield_pct": _num(r.get("yieldPct")),
            "rights": r.get("rights") or None,
        }
        for r in snap.get("dividendHistory") or []
        if isinstance(r, dict) and r.get("year")
    ]
    anns = []
    for a in _clean(_value_after(payload, "recentAnnouncements") or []):
        day = _iso(a.get("date"))
        if not day or not a.get("summary"):
            continue
        anns.append(
            Announcement(
                symbol=symbol,
                published_date=day,
                title=_strip_code(a["summary"], symbol),
                body=a.get("body") or "",
                category=a.get("type"),
                source_id=str(a["id"]) if a.get("id") else None,
            )
        )
    interim = _clean(_value_after(payload, "interimFinancials"))
    return CompanyPage(symbol, profile, anns, annual, dividends, interim if isinstance(interim, dict) else None)


def parse_disclosures(html: str) -> list[Announcement]:
    """The market-wide 'News & Disclosures' feed (newest first)."""
    items = _value_after(rsc_payload(html), "disclosures")
    if not isinstance(items, list):
        raise SourceError("news page has no disclosures list (layout changed?)")
    out = []
    for a in _clean(items):
        code = str(a.get("code") or "").strip().upper()
        day = _iso(a.get("filedAt")) or _iso(a.get("date"))
        if not code or not day or not a.get("summary"):
            continue
        t = a.get("time")
        out.append(
            Announcement(
                symbol=code,
                published_date=day,
                title=_strip_code(a["summary"], code),
                body=a.get("body") or "",
                category=a.get("type"),
                published_time=t if isinstance(t, str) and re.fullmatch(r"\d{2}:\d{2}", t) else None,
                source_id=str(a["id"]) if a.get("id") else None,
            )
        )
    return out


# ------------------------------------------------------------------------------------------------------ client
class DSECompanyClient:
    REQUEST_GAP_S = 1.5
    USER_AGENT = "Mozilla/5.0 (compatible; dse-signal-portal/2.0)"

    def __init__(self, base_url: str = "https://www.dse.com.bd", timeout: float = 40.0, retries: int = 2, gap_s: float | None = None):
        self.base, self.timeout, self.retries = base_url.rstrip("/"), timeout, retries
        self.gap = self.REQUEST_GAP_S if gap_s is None else gap_s
        self._last = 0.0
        self.requests = 0

    def _get_html(self, path: str) -> str:
        url = f"{self.base}{path}"
        headers = {"User-Agent": self.USER_AGENT, "Accept": "text/html", "Accept-Encoding": "gzip"}
        err = None
        for attempt in range(1, self.retries + 1):
            wait = self.gap - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            self.requests += 1
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=self.timeout) as resp:  # nosec B310
                    raw = resp.read()
                    if resp.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                    return raw.decode("utf-8", errors="replace")
            except urllib.error.HTTPError as exc:
                err = f"HTTP {exc.code} for {url}"
                if exc.code in (400, 401, 403, 404, 410):
                    break
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                err = f"{type(exc).__name__}: {exc} for {url}"
            time.sleep(3 * attempt)
        raise SourceError(err or f"request failed: {url}")

    def company(self, symbol: str) -> CompanyPage:
        return parse_company(self._get_html(f"/company/{urllib.parse.quote(symbol, safe='')}"), symbol)

    def latest_disclosures(self) -> list[Announcement]:
        return parse_disclosures(self._get_html("/news"))
