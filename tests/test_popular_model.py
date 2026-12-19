"""LLM_MODEL=auto: the provider's most popular model, checked against the key's model list, with a static fallback.

No test reads the real rankings page or talks to a model provider."""

import json
import os
import tempfile
import unittest
from unittest import mock

from app.services import popular_model as pm
from app.services.llm_client import LLMError, ModelRouter, OpenAICompatibleClient

FAKE_KEY = "test-key-not-a-real-secret"


def page(period_models: dict[str, list[str]]) -> str:
    """The shape of the real page: the ranking is JSON inside an escaped script string."""
    data = {
        "rankings": {
            p: {
                "generatedAt": "2026-12-18T23:57:20.971Z",
                "periodDays": 1,
                "models": [{"rank": i + 1, "id": m, "share": 1} for i, m in enumerate(ms)],
            }
            for p, ms in period_models.items()
        }
    }
    escaped = json.dumps(data, separators=(",", ":")).replace('"', '\\"')
    return f'<html><script>self.__next_f.push([1,"1f:[\\"$\\",null,{escaped}]"])</script><h3>other-model</h3></html>'


class Picker(pm.PopularModelPicker):
    def __init__(self, ranking=None, available=None, **kw):
        super().__init__("https://llm.example.com/v1", FAKE_KEY, "https://rank.example.com/", "static-model", **kw)
        self.ranking, self.available, self.calls = ranking, available, 0

    def fetch_ranking(self):
        self.calls += 1
        if isinstance(self.ranking, Exception):
            raise self.ranking
        return self.ranking

    def fetch_available(self):
        if isinstance(self.available, Exception):
            raise self.available
        return self.available


class ParseTest(unittest.TestCase):
    def test_reads_the_period_in_rank_order(self):
        html = page({"24h": ["alpha-1", "beta-2"], "7d": ["beta-2", "alpha-1"], "30d": ["gamma"]})
        self.assertEqual(pm.parse_rankings(html, "24h"), ["alpha-1", "beta-2"])
        self.assertEqual(pm.parse_rankings(html, "7d"), ["beta-2", "alpha-1"])
        self.assertEqual(pm.parse_rankings(html, "30d"), ["gamma"])

    def test_unknown_format_and_odd_ids_give_nothing(self):
        self.assertEqual(pm.parse_rankings("<html>Most popular: x</html>"), [])
        self.assertEqual(pm.parse_rankings(page({"24h": ["<script>", "ok-model"]})), ["ok-model"])

    def test_auto_values(self):
        self.assertTrue(pm.is_auto("auto") and pm.is_auto(" Popular "))
        self.assertFalse(pm.is_auto("deepseek-v4.1-flash-1214") or pm.is_auto(""))


class PickerTest(unittest.TestCase):
    def test_uses_the_top_model_when_the_key_lists_it(self):
        p = Picker(["top", "second"], {"top", "second"})
        self.assertEqual(p.current(), "top")
        self.assertEqual(p.current(), "top")
        self.assertEqual(p.calls, 1)  # cached until the next daily check
        self.assertTrue(p.info()["from_ranking"])

    def test_falls_back_when_the_top_model_is_not_available(self):
        p = Picker(["top"], {"something-else"})
        self.assertEqual(p.current(), "static-model")
        self.assertIn("not available", p.info()["last_error"])

    def test_any_failure_keeps_the_last_good_pick_or_the_fallback(self):
        for ranking, available in [(OSError("down"), {"x"}), ([], {"x"}), (["x"], OSError("401")), (["x"], set())]:
            self.assertEqual(Picker(ranking, available).current(), "static-model")
        p = Picker(["good"], {"good"})
        self.assertEqual(p.current(), "good")
        p.ranking, p._state["next_check"] = ValueError("format changed"), 0
        self.assertEqual(p.current(), "good")

    def test_cache_file_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "popular_model.json")
            self.assertEqual(Picker(["cached"], {"cached"}, cache_path=path).current(), "cached")
            again = Picker(OSError("offline"), set(), cache_path=path)
            self.assertEqual(again.current(), "cached")
            self.assertEqual(again.calls, 0)
            self.assertNotIn(FAKE_KEY, open(path).read() + repr(again))

    def test_refuses_a_non_https_source(self):
        p = pm.PopularModelPicker("https://llm.example.com/v1", FAKE_KEY, "http://rank.example.com/", "static-model")
        self.assertEqual(p.current(), "static-model")


class RouterTest(unittest.TestCase):
    def test_auto_resolves_for_every_role_and_falls_back(self):
        base = OpenAICompatibleClient("https://llm.example.com/v1", FAKE_KEY, "auto", retries=0)
        r = ModelRouter(base, "auto", "auto", ["static-model"], picker=Picker(["popular"], {"popular", "static-model"}))
        self.assertEqual(r.model, "popular")
        self.assertEqual(r.chain("research"), ["popular", "static-model"])
        sent = []

        def post(payload):
            sent.append(payload["model"])
            if payload["model"] == "popular":
                raise LLMError("404: model not found", 404, False)
            return {"choices": [{"message": {"content": "OK"}}], "usage": {}}

        with mock.patch.object(base, "_post", side_effect=post):
            self.assertEqual(r.chat([], role="final").model, "static-model")
        self.assertEqual(sent, ["popular", "static-model"])

    def test_without_a_picker_auto_is_left_alone(self):
        base = OpenAICompatibleClient("https://llm.example.com/v1", FAKE_KEY, "m", retries=0)
        self.assertEqual(ModelRouter(base, "fixed", "", ["b"]).chain("final"), ["fixed", "b"])
