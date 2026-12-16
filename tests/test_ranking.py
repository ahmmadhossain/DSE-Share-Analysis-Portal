"""Top 10 ranking model: no look-ahead, walk-forward hygiene, learning a planted effect, immutable lists, evaluation."""

import sqlite3
import unittest
from unittest import mock

import numpy as np
import pandas as pd

from app.services.ranking import backtest as bt
from app.services.ranking import config, service, store
from app.services.ranking import features as F
from app.services.ranking import model as M
from dse_core.db import get_connection, init_db
from dse_core.db import repository as repo

N_SYMBOLS = 30
N_DAYS = 340


def build_db(n_days: int = N_DAYS, seed: int = 1) -> sqlite3.Connection:
    """30 equities over n_days business days with a planted, learnable effect: strong next-day mean reversion
    (tomorrow's return = -0.4 x today's + noise). Share Z00 is category Z, ILLQ trades tiny amounts."""
    rng = np.random.default_rng(seed)
    c = get_connection(":memory:")
    init_db(c)
    days = pd.bdate_range("2024-01-01", periods=n_days)
    rows = []
    for i in range(N_SYMBOLS):
        sym = "Z00" if i == 0 else "ILLQ" if i == 1 else f"S{i:02d}"
        repo.upsert_ticker_meta(c, sym, "Bank" if i % 2 else "Textile", "Z" if i == 0 else "A", "EQ")
        r = np.zeros(n_days)
        for t in range(1, n_days):
            r[t] = np.clip(-0.4 * r[t - 1] + rng.normal(0, 0.02), -0.09, 0.09)
        close = 50 * np.exp(np.cumsum(r))
        vol = np.full(n_days, 10.0 if sym == "ILLQ" else 200_000.0)
        for d, cl, v, rr in zip(days, close, vol, r):
            o = cl / (1 + rr / 2)
            rows.append((sym, d.strftime("%Y-%m-%d"), o, max(o, cl) * 1.01, min(o, cl) * 0.99, cl, v, None, None, "dse"))
    repo.bulk_upsert_daily(c, rows)
    return c


class _Small(unittest.TestCase):
    """Run with 10-code market days and short windows so the synthetic market is enough."""

    def setUp(self):
        self.patches = [
            mock.patch.object(F, "MARKET_DAY_MIN_CODES", 10),
            mock.patch.object(config, "WARMUP_SESSIONS", 130),
            mock.patch.object(config, "RANK_RANDOM_TRIALS", 200),
        ]
        for p in self.patches:
            p.start()
        self.c = build_db()

    def tearDown(self):
        for p in self.patches:
            p.stop()


class FeatureTests(_Small):
    def test_features_use_no_future_data(self):
        days = F.market_days(self.c)
        t = days[250]
        full = F.build_panel(self.c, days[200])
        cut = F.build_panel(self.c, days[200], last_day=t)
        cols = F.all_features()
        a = full[full["date"] == t].set_index("symbol")[cols].sort_index()
        b = cut[cut["date"] == t].set_index("symbol")[cols].sort_index()
        pd.testing.assert_frame_equal(a, b, check_exact=False, rtol=1e-5)

    def test_target_is_next_session_close_to_close(self):
        days = F.market_days(self.c)
        p = F.build_panel(self.c, days[200])
        g = p[p["symbol"] == "S05"].set_index("date")
        t, t1 = days[260], days[261]
        self.assertAlmostEqual(g.at[t, "fwd_ret"], g.at[t1, "close"] / g.at[t, "close"] - 1, places=6)
        self.assertTrue(np.isnan(g.at[days[-1], "fwd_ret"]))  # unknown until the next session arrives

    def test_untraded_next_session_counts_as_unchanged(self):
        days = F.market_days(self.c)
        self.c.execute("DELETE FROM ohlcv WHERE symbol='S07' AND datetime=?", (days[300],))
        p = F.build_panel(self.c, days[250]).set_index(["symbol", "date"])
        self.assertEqual(p.loc[("S07", days[299]), "fwd_ret"], 0.0)
        self.assertEqual(p.loc[("S07", days[299]), "next_traded"], 0.0)
        self.assertEqual(p.loc[("S07", days[300]), "volume"], 0.0)

    def test_news_counts_only_after_its_day(self):
        days = F.market_days(self.c)
        self.c.execute(
            "INSERT INTO company_news (id, symbol, published_date, event_type, title, sentiment) VALUES ('x','S03',?, 'earnings','EPS up', 0.8)",
            (days[280],),
        )
        p = F.build_panel(self.c, days[270]).set_index(["symbol", "date"])
        self.assertEqual(p.loc[("S03", days[280]), "news_cnt_5"], 0.0)
        self.assertEqual(p.loc[("S03", days[281]), "news_cnt_5"], 1.0)
        self.assertEqual(p.loc[("S03", days[281]), "earnings_10"], 1.0)

    def test_eligibility_filters(self):
        days = F.market_days(self.c)
        p = F.build_panel(self.c, days[-1])
        p.loc[p["symbol"] == "S04", "limit_up"] = 1.0
        el = set(p.loc[M.eligible(p, 1.0).to_numpy(), "symbol"])
        self.assertNotIn("Z00", el)  # excluded category
        self.assertNotIn("ILLQ", el)  # illiquid
        self.assertNotIn("S04", el)  # locked at the upper limit: cannot be bought
        self.assertIn("S05", el)


class WalkForwardTests(_Small):
    def test_training_days_end_before_each_test_block(self):
        days = [f"d{i:03d}" for i in range(300)]
        plan = bt.folds(days, sessions=60, train_sessions=150, every=20)
        self.assertEqual(sum(len(te) for _, te in plan), 60)
        for train, test in plan:
            gap = days.index(test[0]) - days.index(train[-1])
            self.assertGreater(gap, config.PURGE_SESSIONS)  # the last label (one session ahead) is still before the block
            self.assertLessEqual(len(train), 150)

    def test_backtest_finds_the_planted_effect(self):
        days = F.market_days(self.c)
        panel = F.add_targets(F.build_panel(self.c, days[100]))
        res = bt.run(panel, sessions=60, train_sessions=170, every=30, fast=True)
        s = res["summary"]
        self.assertEqual(s["days"], 60)
        self.assertGreater(s["rank_ic_mean"], 0.2)
        self.assertGreater(s["hit_rate_beat_market"], s["base_rate_beat_market"] + 0.1)
        self.assertGreater(s["mean_excess"], 0)
        self.assertLess(s["p_value_vs_random"], 0.05)
        self.assertTrue(s["beats_baselines"])
        self.assertLess(s["mean_net_ret"], s["mean_top_ret"])  # costs are charged
        picked = set(res["picks"]["symbol"])
        self.assertFalse({"Z00", "ILLQ"} & picked)

    def test_no_edge_on_pure_noise(self):
        rng = np.random.default_rng(3)
        days = F.market_days(self.c)
        panel = F.add_targets(F.build_panel(self.c, days[100]))
        panel["fwd_ret"] = np.where(panel["fwd_ret"].notna(), rng.normal(0, 0.02, len(panel)), np.nan)
        panel = F.add_targets(panel)
        s = bt.run(panel, sessions=60, train_sessions=170, every=30, fast=True)["summary"]
        self.assertLess(abs(s["rank_ic_mean"]), 0.1)
        self.assertFalse(s["significant"])


class PromotionTests(unittest.TestCase):
    def test_rules(self):
        good = {"beats_baselines": True, "mean_net_excess": 0.001}
        bad = {"beats_baselines": False, "mean_net_excess": -0.001}
        self.assertTrue(bt.promote(bad, None, pd.DataFrame(), None)[0])  # first model always goes live (flagged)
        self.assertFalse(bt.promote(bad, good, pd.DataFrame(), None)[0])
        dates = pd.bdate_range("2025-01-01", periods=90).strftime("%Y-%m-%d")
        new = pd.DataFrame({"date": dates, "net_excess": 0.002})
        cur = pd.DataFrame({"date": dates, "net_excess": 0.003})
        self.assertFalse(bt.promote(good, good, new, cur)[0])  # worse than the current model on the common days
        self.assertTrue(bt.promote(good, good, cur, new)[0])


class ServiceTests(_Small):
    def test_train_generate_evaluate(self):
        with mock.patch.object(config, "RANK_TRAIN_SESSIONS", 170):
            out = service.train(self.c, sessions=40, train_sessions=170, every=40, fast=True)
        self.assertEqual(out["status"], "ok", out)
        self.assertTrue(out["promoted"])
        prod = store.production(self.c)
        self.assertEqual(prod["version"], out["version"])

        # Generate the list for the latest session, minus the last day (so it can then be evaluated).
        last = F.market_days(self.c)[-1]
        saved = self.c.execute("SELECT symbol, datetime, open, high, low, close, volume FROM ohlcv WHERE datetime=?", (last,)).fetchall()
        self.c.execute("DELETE FROM ohlcv WHERE datetime=?", (last,))
        self.c.commit()
        day = service.daily(self.c)
        self.assertEqual(day["generate"]["status"], "ok", day)
        as_of = day["generate"]["as_of"]
        lst = service.top10(self.c)
        self.assertEqual(lst["as_of"], as_of)
        self.assertEqual(len(lst["picks"]), config.RANK_TOP_N)
        self.assertTrue(all(p["reasons"] for p in lst["picks"]))
        self.assertFalse(lst["evaluated"])
        self.assertEqual(service.daily(self.c)["generate"]["status"], "exists")  # one list per session

        with self.assertRaises(sqlite3.IntegrityError):  # stored lists are immutable
            self.c.execute("UPDATE top10_predictions SET score=0 WHERE as_of=?", (as_of,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute("DELETE FROM top10_predictions WHERE as_of=?", (as_of,))

        repo.bulk_upsert_daily(self.c, [(s, d, o, h, lo, cl, v, None, None, "dse") for s, d, o, h, lo, cl, v in saved])
        out = service.daily(self.c)
        self.assertEqual(out["evaluate"]["evaluated"], config.RANK_TOP_N)
        lst = service.top10(self.c, as_of)
        self.assertTrue(lst["evaluated"])
        p0 = lst["picks"][0]
        close_next = self.c.execute("SELECT close FROM ohlcv WHERE symbol=? AND datetime=?", (p0["symbol"], last)).fetchone()[0]
        self.assertAlmostEqual(p0["ret"], close_next / p0["close"] - 1, places=6)
        perf = service.performance(self.c)
        self.assertEqual(perf["lists"], 1)
        self.assertIsNotNone(perf["hit_rate"])
        agent = service.top10_for_agent(self.c)
        self.assertTrue(agent["available"])
        self.assertEqual(len(agent["picks"]), config.RANK_TOP_N)
        self.assertIn("not investment advice", agent["disclaimer"])
        self.assertEqual(service.backtest_view(self.c)["summary"]["days"], 40)

    def test_model_round_trip(self):
        days = F.market_days(self.c)
        panel = F.add_targets(F.build_panel(self.c, days[100]))
        m, _ = bt.latest_fit(panel, 170, fast=True)
        m2 = M.RankModel.loads(m.dumps())
        day = panel[panel["date"] == days[-1]]
        np.testing.assert_allclose(m.score(day), m2.score(day))


try:
    from fastapi.testclient import TestClient

    from app.deps import get_conn
    from app.main import app

    HAVE_WEB = True
except ImportError:  # pragma: no cover
    HAVE_WEB = False


@unittest.skipUnless(HAVE_WEB, "fastapi/httpx not installed")
class RankingApiTests(_Small):
    def setUp(self):
        super().setUp()
        app.dependency_overrides[get_conn] = lambda: self.c
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        super().tearDown()

    def test_endpoints_before_any_model(self):
        self.assertEqual(self.client.get("/api/v1/ranking/top10").status_code, 404)
        self.assertEqual(self.client.get("/api/v1/ranking/backtest").status_code, 404)
        self.assertEqual(self.client.get("/api/v1/ranking/previous").status_code, 404)
        st = self.client.get("/api/v1/ranking/status").json()
        self.assertIsNone(st["production_model"])
        self.assertEqual(self.client.get("/api/v1/ranking/performance").json()["lists"], 0)
        self.assertFalse(self.client.get("/api/v1/ranking/agent").json()["available"])
        self.assertEqual(self.client.get("/api/v1/ranking/models").json()["models"], [])
        run = self.client.post("/api/v1/ranking/run").json()
        self.assertEqual(run["generate"]["status"], "no_model")

    def test_endpoints_after_training(self):
        service.train(self.c, sessions=40, train_sessions=170, every=40, fast=True)
        self.client.post("/api/v1/ranking/run")
        top = self.client.get("/api/v1/ranking/top10").json()
        self.assertEqual(len(top["picks"]), config.RANK_TOP_N)
        bt_view = self.client.get("/api/v1/ranking/backtest").json()
        self.assertEqual(len(bt_view["daily"]), 40)
        self.assertEqual(len(self.client.get("/api/v1/ranking/models").json()["models"]), 1)
        self.assertEqual(len(self.client.get("/api/v1/ranking/history").json()["lists"]), 1)
        self.assertEqual(self.client.get("/api/v1/ranking/top10", params={"as_of": "2001-01-01"}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
