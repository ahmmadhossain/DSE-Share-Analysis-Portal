"""Company news and financials module: page parsing, text facts, storage, refresh jobs, event study, fundamentals."""

import json
import unittest

import numpy as np
from _market_data import AS_OF, build_db

from app.services import company_data, company_insights, event_study
from app.services.dse_archive import SourceError
from app.services.dse_company import Announcement, classify, extract_facts, parse_company, parse_disclosures, sentiment


def page(*objects) -> str:
    """A page shaped like the DSE site: the data travels in self.__next_f.push([1, "<json text>"]) script chunks."""
    payload = "".join(f"1:{json.dumps(o)}\n" for o in objects)
    half = len(payload) // 2
    chunks = [payload[:half], payload[half:]]
    return "<html><body>" + "".join(f"<script>self.__next_f.push([1,{json.dumps(c)}])</script>" for c in chunks) + "</body></html>"


COMPANY = {
    "code": "RISE",
    "name": "Rise Ltd.",
    "sector": "Bank",
    "category": "A",
    "board": "PUBLIC",
    "price": 40.0,
    "eps": 2.0,
    "nav": 20.0,
    "pe": 20.0,
    "dividendYield": 2.5,
    "faceValue": 10,
    "yearEnd": "December",
    "agmDate": "18-12-2024",
    "asOfDate": "2025-03-31",
    "sharePattern": [{"date": "Dec 31, 2024", "pattern": {"sponsor": 30, "public": 70}}],
    "dividendHistory": [{"year": 2024, "cash": 10, "stock": 5, "yieldPct": 2.5, "rights": ""}],
    "multiYearFinancials": [
        {"year": 2023, "epsBasic": 1.0, "nav": 18.0, "profit": 50, "pe": 20, "dividendPct": "10", "dividendYield": 3.0},
        {"year": 2024, "epsBasic": 1.5, "nav": 19.0, "profit": 75, "pe": "$undefined", "dividendPct": "10, 5%B", "dividendYield": 2.5},
    ],
}
ANNOUNCEMENTS = {
    "recentAnnouncements": [
        {
            "id": "11",
            "type": "Financials",
            "date": "31 Mar 2025",
            "summary": "Q3 Financials",
            "body": "(Q3 Un-audited): EPS was Tk. 0.40 for January-March 2025 as against Tk. (0.10) for January-March 2024. "
            "NAV per share was Tk. 19.50 as on March 31, 2025.",
        },
        {
            "id": "12",
            "type": "Dividend",
            "date": "02 Feb 2025",
            "summary": "Dividend Declaration",
            "body": "The Board of Directors has recommended 10% Cash and 5% Stock Dividend for the year ended December 31, 2024. "
            "Record Date: 23.02.2025.",
        },
    ],
    "interimFinancials": {"periodEnds": {"q3": "202503"}, "rows": [{"metric": "EPS", "q3": 0.4, "q2": "$undefined"}]},
}
FEED = {
    "disclosures": [
        {
            "id": "psi-1",
            "code": "RISE",
            "type": "Price sensitive",
            "date": "31 Mar 2025",
            "time": "15:10",
            "summary": "RISE: Q3 Financials",
            "body": ANNOUNCEMENTS["recentAnnouncements"][0]["body"],
            "filedAt": "2025-03-31",
        },
        {
            "id": "psi-2",
            "code": "FALL",
            "type": "Price sensitive",
            "date": "28 Mar 2025",
            "time": "11:00",
            "summary": "FALL: Q3 Financials",
            "body": "EPS was Tk. 0.10 for January-March 2025 as against Tk. 0.30 for January-March 2024.",
            "filedAt": "2025-03-28",
        },
        {
            "id": "psi-3",
            "code": "EXCH",
            "type": "Price sensitive",
            "date": "31 Mar 2025",
            "time": "14:58",
            "summary": "DSE NEWS: Turnover",
            "body": "",
        },
    ]
}


class FakeClient:
    def __init__(self, fail=()):
        self.fail, self.calls = set(fail), []

    def company(self, symbol):
        self.calls.append(symbol)
        if symbol in self.fail or "*" in self.fail:
            raise SourceError(f"HTTP 503 for /company/{symbol}")
        return parse_company(page({"layout": 1}, dict(COMPANY, code=symbol), ANNOUNCEMENTS), symbol)

    def latest_disclosures(self):
        self.calls.append("/news")
        if "news" in self.fail:
            raise SourceError("timed out")
        return parse_disclosures(page(FEED))


class ParsingTests(unittest.TestCase):
    def test_company_page(self):
        p = parse_company(page({"nav": [1]}, COMPANY, ANNOUNCEMENTS), "RISE")
        self.assertEqual(
            (p.profile["name"], p.profile["eps"], p.profile["nav"], p.profile["year_end"]), ("Rise Ltd.", 2.0, 20.0, "December")
        )
        self.assertEqual(p.profile["agm_date"], "2024-12-18")
        self.assertEqual([y["year"] for y in p.annual], [2023, 2024])
        self.assertIsNone(p.annual[1]["pe"])  # "$undefined" is the site's placeholder for a missing value
        self.assertEqual(p.dividends[0], {"year": 2024, "cash_pct": 10.0, "stock_pct": 5.0, "yield_pct": 2.5, "rights": None})
        self.assertEqual([a.published_date for a in p.announcements], ["2025-03-31", "2025-02-02"])
        self.assertIsNone(p.interim["rows"][0]["q2"])
        with self.assertRaises(SourceError):
            parse_company(page(COMPANY), "OTHER")
        with self.assertRaises(SourceError):
            parse_company("<html>no data</html>", "RISE")

    def test_feed(self):
        items = parse_disclosures(page(FEED))
        self.assertEqual([(a.symbol, a.published_time) for a in items], [("RISE", "15:10"), ("FALL", "11:00"), ("EXCH", "14:58")])
        self.assertEqual(items[0].title, "Q3 Financials")  # the code prefix is dropped, so it matches the company page item
        rise_from_company = parse_company(page(COMPANY, ANNOUNCEMENTS), "RISE").announcements[0]
        self.assertEqual(items[0].key, rise_from_company.key)

    def test_facts_from_text(self):
        f = extract_facts("Q3 Financials", ANNOUNCEMENTS["recentAnnouncements"][0]["body"])
        self.assertEqual((f["eps"], f["eps_prev"], f["nav"]), (0.4, -0.1, 19.5))  # (0.10) is a loss
        f = extract_facts("Dividend Declaration", ANNOUNCEMENTS["recentAnnouncements"][1]["body"])
        self.assertEqual((f["cash_dividend_pct"], f["stock_dividend_pct"], f["record_date"]), (10.0, 5.0, "2025-02-23"))
        self.assertEqual(extract_facts("x", "will remain suspended on record date i.e., 19-Nov-2026.")["record_date"], "2026-11-19")
        self.assertEqual(extract_facts("x", "Record Date: November 23, 2025")["record_date"], "2025-11-23")
        f = extract_facts("Dividend Declaration", "The Board has recommended No dividend for the year.")
        self.assertEqual((f["cash_dividend_pct"], f["stock_dividend_pct"]), (0.0, 0.0))

    def test_classify_and_sentiment(self):
        self.assertEqual(classify("Q1 Financials", "Notice"), "earnings")
        self.assertEqual(classify("Dividend Declaration", "Dividend"), "dividend")
        self.assertEqual(classify("Suspension for Record Date", "Notice"), "corporate_action")
        self.assertEqual(classify("Daily NAV", "Price sensitive"), "notice")
        self.assertEqual(classify("Credit Rating Result", "Rating"), "rating")
        self.assertEqual(classify("Board Meeting schedule under LR 16(1)", "Notice"), "board_meeting")
        self.assertEqual(classify("Appointment of CEO", "Price sensitive"), "price_sensitive")
        self.assertEqual(sentiment("Q1", "", "earnings", {"eps": 0.5, "eps_prev": 0.25}), (1.0, "positive"))
        self.assertEqual(sentiment("Q1", "", "earnings", {"eps": 0.2, "eps_prev": 0.25})[1], "negative")
        self.assertEqual(sentiment("Div", "", "dividend", {"cash_dividend_pct": 0, "stock_dividend_pct": 0})[1], "negative")
        self.assertEqual(sentiment("Suspension for Record Date", "suspended", "corporate_action", {})[1], "neutral")
        self.assertEqual(sentiment("News", "The factory was fined and production decreased", "price_sensitive", {})[1], "negative")


class StorageAndJobTests(unittest.TestCase):
    def setUp(self):
        self.c = build_db()

    def test_store_is_idempotent_and_merges_feeds(self):
        client = FakeClient()
        out = company_data.refresh_companies(self.c, client, ["RISE"])
        self.assertEqual((out["status"], out["ok"], out["new_announcements"]), ("ok", 1, 2))
        again = company_data.refresh_companies(self.c, client, ["RISE"], force=True)
        self.assertEqual(again["new_announcements"], 0)
        polled = company_data.poll_latest(self.c, client)
        self.assertEqual(polled["new"], 2)  # FALL and EXCH; RISE's item is already stored
        self.assertEqual(polled["follow_up"], ["FALL"])  # new results of a known share: its page is read too
        rise = self.c.execute(
            "SELECT published_time, eps, sentiment_label FROM company_news WHERE symbol='RISE' AND event_type='earnings'"
        ).fetchall()
        self.assertEqual([tuple(r) for r in rise], [("15:10", 0.4, "positive")])  # the feed's time filled in, one row only
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM company_financials").fetchone()[0], 4)
        st = company_data.status(self.c)
        self.assertEqual((st["companies_read"], st["jobs"]["poll"]["status"]), (2, "ok"))

    def test_due_skips_recent_reads(self):
        client = FakeClient()
        company_data.refresh_companies(self.c, client, ["RISE", "FLAT"])
        client.calls.clear()
        out = company_data.refresh_companies(self.c, client, ["RISE", "FLAT", "FALL"])
        self.assertEqual(client.calls, ["FALL"])
        self.assertEqual(out["requested"], 1)
        self.assertEqual(company_data.universe(self.c), ["FALL", "FLAT", "OLD", "RISE"])  # active tradable shares

    def test_failures_keep_stored_data(self):
        company_data.refresh_companies(self.c, FakeClient(), ["RISE"])
        out = company_data.refresh_companies(self.c, FakeClient(fail={"*"}), ["RISE", "FLAT", "FALL", "OLD", "A", "B", "C"], force=True)
        self.assertEqual(out["status"], "failed")
        self.assertIn("_aborted", out["failed"])  # stops after five failures in a row instead of hammering the site
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM company_news WHERE symbol='RISE'").fetchone()[0], 2)
        self.assertEqual(company_data.symbol_freshness(self.c, "A")["status"], "failed")
        self.assertEqual(company_data.symbol_freshness(self.c, "RISE")["status"], "ok")  # never reached: codes go in order
        company_data.refresh_companies(self.c, FakeClient(fail={"RISE"}), ["RISE"], force=True)
        log = company_data.symbol_freshness(self.c, "RISE")
        self.assertEqual(log["status"], "failed")
        self.assertIsNotNone(log["last_success"])  # the last good read is still known
        self.assertEqual(company_data.poll_latest(self.c, FakeClient(fail={"news"}))["status"], "failed")
        self.assertEqual(company_data.status(self.c)["jobs"]["poll"]["status"], "failed")


class EventStudyTests(unittest.TestCase):
    def setUp(self):
        event_study.clear_cache()
        self.c = build_db()

    def add(self, symbol, day, title="Q3 Financials", body="EPS was Tk. 0.4 as against Tk. 0.2", time=None, category="Financials"):
        company_data.store_announcements(self.c, [Announcement(symbol, day, title, body, category, time)])

    def test_reaction_to_a_volume_spike(self):
        self.add("FLAT", AS_OF)  # FLAT is flat at 50, volume x5 on the last day
        self.add("FLAT", AS_OF, title="Board Meeting", body="later", time="15:00", category="Notice")  # after the close: pending
        self.add("FLAT", "2024-01-02", title="Credit Rating Result", category="Rating")  # before any history
        out = event_study.symbol_events(self.c, "FLAT")
        mkt, label = event_study.market_returns(self.c)
        self.assertEqual(label, "equal-weighted average of all stored shares")
        ev = {r["event_type"]: r for r in out["events"]}
        e = ev["earnings"]
        self.assertEqual((e["status"], e["day0"]), ("ok", AS_OF))
        self.assertAlmostEqual(e["abvol_1"], 5.0, places=2)
        self.assertAlmostEqual(e["car_1"], round(-mkt[AS_OF] * 100, 3), places=3)
        self.assertAlmostEqual(e["ret_1"], 0.0)
        self.assertIsNone(e["car_3"])  # not enough days after the event yet
        self.assertEqual(ev["board_meeting"]["status"], "pending")
        self.assertEqual(ev["rating"]["status"], "too little history before the event")
        self.assertEqual(out["by_type"][0]["group"], "earnings")
        self.assertEqual(out["earnings_by_eps_change"][0]["group"], "EPS up")
        self.assertIn("not causation", out["disclaimer"])

    def test_day_zero_rules(self):
        dates = np.array(["2025-03-27", "2025-03-30", "2025-03-31"])
        self.assertEqual(event_study.day_zero(dates, "2025-03-28"), 1)  # a Friday: next session
        self.assertEqual(event_study.day_zero(dates, "2025-03-30", "10:00"), 1)
        self.assertEqual(event_study.day_zero(dates, "2025-03-30", "14:30"), 2)  # at the close: next session
        self.assertIsNone(event_study.day_zero(dates, "2025-04-01"))

    def test_summary_statistics(self):
        rows = [{"status": "ok", "event_type": "dividend", "car_1": v, "abvol_1": 2.0} for v in (1.0, 2.0, 3.0, 4.0, 5.0)]
        s = event_study.summarize(rows, "event_type", horizons=(1,))[0]["horizons"]["1"]
        self.assertEqual((s["n"], s["mean_car"], s["median_car"], s["pct_positive"], s["mean_abnormal_volume"]), (5, 3.0, 3.0, 100.0, 2.0))
        self.assertAlmostEqual(s["t_stat"], 3.0 / (np.std([1, 2, 3, 4, 5], ddof=1) / np.sqrt(5)), places=2)
        self.assertTrue(s["significant"])

    def test_market_study_and_bad_arguments(self):
        self.add("FLAT", AS_OF)
        self.add("RISE", "2025-03-03")
        out = event_study.market_study(self.c, since="2024-01-01")
        self.assertEqual((out["symbols"], out["events_measured"]), (2, 2))
        with self.assertRaises(ValueError):
            event_study.symbol_events(self.c, "FLAT", horizons=[0])
        with self.assertRaises(ValueError):
            event_study.symbol_events(self.c, "FLAT", types=["gossip"])


class FinancialsTests(unittest.TestCase):
    def setUp(self):
        self.c = build_db()

    def test_fundamentals_against_price(self):
        with self.assertRaises(company_insights.NoCompanyData):
            company_insights.financials(self.c, "RISE")
        company_data.refresh_companies(self.c, FakeClient(), ["RISE"])
        f = company_insights.financials(self.c, "RISE")
        y = {r["year"]: r for r in f["annual"]}
        self.assertEqual(y[2024]["fy_end"], "2024-12-31")
        self.assertEqual(y[2024]["eps_growth_pct"], 50.0)
        self.assertIsNotNone(y[2024]["price_fy_end"])
        self.assertIsNone(y[2023]["price_fy_end"])  # before the stored history
        cur = f["current"]
        self.assertEqual(cur["price_date"], AS_OF)
        self.assertAlmostEqual(cur["pe"], round(cur["price"] / 1.5, 2), places=1)  # latest audited EPS is 2024's 1.5
        self.assertAlmostEqual(cur["dividend_yield_pct"], round(10 * 10 / 100 / cur["price"] * 100, 2), places=1)
        self.assertEqual(f["results_from_announcements"][-1]["eps"], 0.4)
        self.assertEqual(f["freshness"]["status"], "ok")

    def test_news_listing(self):
        company_data.refresh_companies(self.c, FakeClient(), ["RISE"])
        company_data.poll_latest(self.c, FakeClient())
        out = company_insights.news(self.c)
        self.assertEqual(out["count"], 6)  # RISE's 2, the feed's FALL and EXCH, and FALL's page read after its results
        self.assertEqual(out["items"][0]["published_date"], AS_OF)
        self.assertEqual(company_insights.news(self.c, symbol="RISE", event_types=["dividend"])["count"], 1)
        self.assertEqual(company_insights.news(self.c, search="turnover")["items"][0]["symbol"], "EXCH")
        with self.assertRaises(ValueError):
            company_insights.news(self.c, event_types=["gossip"])


if __name__ == "__main__":
    unittest.main()
