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


def entry(inp, out, **kw):
    return {
        "model_type": "text",
        "input_per_million": str(inp),
        "output_per_million": str(out),
        "context_length": 1_000_000,
        "features": ["tool-use", "structured-output"],
        **kw,
    }


class CheapEfficientTest(unittest.TestCase):
    CATALOG = {
        "popular-pricey": entry(1.0, 5.0),
        "mid": entry(0.06, 0.2),
        "cheapest": entry(0.02, 0.14),
        "free-one": entry(0, 0, is_free=True),
        "no-tools": entry(0.01, 0.01, features=["structured-output"]),
        "short": entry(0.01, 0.01, context_length=32_000),
        "outside-top-n": entry(0.001, 0.001),
    }
    RANKING = ["popular-pricey", "mid", "free-one", "no-tools", "short", "cheapest", "outside-top-n"]

    def picker(self, probe=None, available=None, **kw):
        p = Picker(self.RANKING, available or set(self.CATALOG), strategy="cheap_efficient", top_n=6, probe=probe, **kw)
        p.fetch_catalog = lambda: self.CATALOG
        return p

    def test_picks_the_cheapest_eligible_popular_model(self):
        p = self.picker()
        self.assertEqual(p.current(), "cheapest")
        info = p.info()
        self.assertEqual((info["strategy"], info["pick"]["rank"], info["pick"]["price_per_m"]), ("cheap_efficient", 6, 0.05))
        self.assertTrue(any(s.startswith("free-one: free") for s in info["skipped"]))
        self.assertTrue(any(s.startswith("no-tools: no tool-use") for s in info["skipped"]))
        self.assertTrue(any(s.startswith("short: context") for s in info["skipped"]))

    def test_a_model_that_fails_the_live_check_is_skipped(self):
        checked = []

        def probe(m):
            checked.append(m)
            return "no JSON answer (finish_reason length, 0 characters)" if m == "cheapest" else None

        p = self.picker(probe)
        self.assertEqual(p.current(), "mid")
        self.assertEqual(checked, ["cheapest", "mid"])
        self.assertIn("failed the live check", " ".join(p.info()["skipped"]))

    def test_falls_back_when_nothing_passes(self):
        p = self.picker(lambda m: "broken", max_probes=2)
        self.assertEqual(p.current(), "static-model")
        self.assertIn("no candidate passed", p.info()["last_error"])

    def test_only_models_the_key_lists(self):
        self.assertEqual(self.picker(available={"popular-pricey", "mid"}).current(), "mid")

    def test_popular_strategy_also_runs_the_live_check(self):
        p = Picker(["first", "second"], {"first", "second"}, probe=lambda m: "empty" if m == "first" else None)
        self.assertEqual(p.current(), "second")


class ProbeTest(unittest.TestCase):
    def test_probe_needs_a_tool_call_and_json(self):
        from app.services.llm_client import probe_model

        base = OpenAICompatibleClient("https://llm.example.com/v1", FAKE_KEY, "", retries=0)
        tool = {
            "choices": [
                {
                    "message": {"tool_calls": [{"id": "c1", "function": {"name": "get_price", "arguments": '{"symbol": "GP"}'}}]},
                    "finish_reason": "tool_calls",
                }
            ]
        }
        good_json = {"choices": [{"message": {"content": '```json\n{"ok": true}\n```'}, "finish_reason": "stop"}]}
        empty = {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}
        with mock.patch.object(base, "_post", side_effect=[tool, good_json]):
            self.assertIsNone(probe_model(base, "m"))
        with mock.patch.object(base, "_post", side_effect=[tool, empty]):
            self.assertIn("finish_reason length", probe_model(base, "m"))
        with mock.patch.object(base, "_post", side_effect=[empty]):
            self.assertIn("no get_price tool call", probe_model(base, "m"))
        with mock.patch.object(base, "_post", side_effect=LLMError("403 not allowed", 403, False)):
            self.assertIn("403", probe_model(base, "m"))
