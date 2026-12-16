import json
import os
import pathlib
import tempfile
import unittest

import pandas as pd

from app.services.dse_csv import clean_frame, import_frame
from dse_core.db import get_connection, init_db
from model_app.predictor import Predictor
from model_app.training import NotEnoughData, build_dataset, train

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "dse_sample.csv"  # real DSE bars


def seed_db(path, n_days=900, symbols=3):
    raw = pd.read_csv(FIXTURE)
    keep = sorted(raw["Scrip"].unique())[:symbols]
    raw = raw[raw["Scrip"].isin(keep)].groupby("Scrip").tail(n_days)
    c = get_connection(path)
    init_db(c)
    import_frame(c, clean_frame(raw)[0])
    c.close()


class ModelTrainingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.db = os.path.join(cls.tmp, "t.db")
        seed_db(cls.db)
        cls.report = train(cls.db, os.path.join(cls.tmp, "art"))

    def test_report_has_baselines_folds_and_failure_cases(self):
        for tgt in ("success", "stop_hit"):
            t = self.report["targets"][tgt]
            self.assertGreaterEqual(len(t["folds"]), 2)
            self.assertEqual(set(t["mean"]), {"model", "rule_baseline", "constant_baseline"})
            self.assertTrue(t["failure_cases"])
        self.assertEqual(self.report["synthetic_share"], 0.0)  # trained on real DSE bars only

    def test_gate_is_recorded_and_consistent(self):
        from model_app.training import passes_gate

        for tgt in ("success", "stop_hit"):
            t = self.report["targets"][tgt]
            self.assertEqual(t["passes_gate"], passes_gate(t["mean"]))
        out = Predictor(os.path.join(self.tmp, "art")).predict({k: 0.0 for k in self.report["features"]})
        self.assertEqual(out["trusted_success"], self.report["targets"]["success"]["passes_gate"])

    def test_folds_are_chronological_and_purged(self):
        f = self.report["targets"]["success"]["folds"]
        self.assertEqual([x["fold"] for x in f], sorted(x["fold"] for x in f))
        self.assertLess(f[0]["test_to"], f[-1]["test_to"])

    def test_predict_roundtrip_and_validation(self):
        data, _ = build_dataset(self.db)
        pred = Predictor(os.path.join(self.tmp, "art"))
        self.assertTrue(pred.loaded)
        row = data.iloc[-1].to_dict()
        out = pred.predict({k: row[k] for k in self.report["features"]})
        self.assertTrue(0 <= out["p_success"] <= 1 and 0 <= out["p_stop"] <= 1)
        with self.assertRaises(ValueError):
            pred.predict({"rsi": 50.0})
        self.assertEqual(json.loads(pathlib.Path(self.tmp, "art", "metrics.json").read_text())["version"], out["model_version"])


class NotEnoughDataTests(unittest.TestCase):
    def test_small_db_raises(self):
        tmp = tempfile.mkdtemp()
        db = os.path.join(tmp, "s.db")
        seed_db(db, n_days=100, symbols=1)
        with self.assertRaises(NotEnoughData):
            train(db, os.path.join(tmp, "a"))


if __name__ == "__main__":
    unittest.main()
