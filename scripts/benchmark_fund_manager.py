"""Compare language models for the AI fund manager on the same data, under a total spending cap.

    python scripts/benchmark_fund_manager.py --models claude-opus-5 claude-haiku-5.5 claude-haiku-5.5:claude-opus-5
    python scripts/benchmark_fund_manager.py --models claude-opus-5 --repeats 2 --budget 0.8 --json out.json

A model spec is either one id (it researches and writes the report) or research:final (a cheaper model gathers the data,
a stronger one writes the report). Every run sees the same database, the same signal scan and the same prompts. The
database is opened read-only in spirit: runs are not stored (the agent's tools never write).

Needs LLM_API_KEY and LLM_BASE_URL in the environment (never put the key on the command line). Runs stop once the total
spent reaches --budget; each run is also capped at the smaller of FUND_MANAGER_MAX_COST_USD and what is left.

Score (0-100), checked automatically:
  40  schema: a complete report (market view, risk level, decision, summary; reason when there is no candidate)
  30  grounding: share of the numbers quoted in the picks' rationale and evidence that appear in the data the model saw
  15  evidence: every pick cites at least two tool facts (or a reasoned "no candidate")
  15  engine agreement: no pick had to be dropped or corrected by the portal's checks (allocation cap, engine rating)
With --repeats 2 or more, "consistency" is the average overlap (Jaccard) of the picks between repeats of one model.
"""

import argparse
import json
import os
import re
import sys
import time

import _bootstrap  # noqa: F401

from app import settings
from app.services import fund_manager as fm
from app.services.fund_manager_tools import ToolContext
from app.services.llm_client import LLMError, ModelRouter, OpenAICompatibleClient
from app.services.ml_client import ModelClient
from dse_core.config import get_config
from dse_core.db import get_connection, init_db

NUM_RE = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")


class Recorder:
    """Passes calls through and keeps the last request, so the benchmark can see the data the model was given."""

    def __init__(self, inner):
        self.inner, self.model, self.last_messages = inner, inner.model, []
        self.research_model, self.final_model = inner.research_model, inner.final_model

    def chat(self, messages, tools=None, max_tokens=2000, tool_choice=None, role="final"):
        self.last_messages = messages
        return self.inner.chat(messages, tools, max_tokens, tool_choice, role)


def numbers(text: str) -> list[str]:
    out = []
    for m in NUM_RE.findall(text or ""):
        v = m.replace(",", "")
        try:
            x = float(v)
        except ValueError:
            continue
        if abs(x) >= 10 or "." in v:  # small whole numbers are usually counts ("3 timeframes"), not data
            out.append(v)
    return out


def grounded(num: str, seen: str) -> bool:
    x = float(num)
    variants = {num, f"{x:g}", f"{x:.0f}", f"{x:.1f}", f"{x:.2f}", f"{abs(x):g}"}
    return any(v in seen for v in variants)


def score(out: dict, seen: str) -> dict:
    rep = out.get("report") or {}
    schema = bool(
        rep.get("market_view")
        and rep.get("summary")
        and rep.get("market_risk") in ("low", "medium", "high")
        and (rep.get("picks") or rep.get("no_candidate_reason"))
    )
    picks = rep.get("picks") or []
    nums = [n for p in picks for n in numbers(" ".join([p.get("rationale", ""), *p.get("evidence", [])]))]
    ground = sum(grounded(n, seen) for n in nums) / len(nums) if nums else (1.0 if schema else 0.0)
    evidence = all(len(p.get("evidence") or []) >= 2 for p in picks) if picks else bool(rep.get("no_candidate_reason"))
    clean = schema and not rep.get("checks")
    total = 40 * schema + 30 * ground + 15 * evidence + 15 * clean
    return {
        "schema_ok": schema,
        "grounded_pct": round(ground * 100, 1),
        "numbers_checked": len(nums),
        "evidence_ok": evidence,
        "engine_agreement": clean,
        "score": round(total, 1),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=os.getenv("DB_PATH", str(_bootstrap.ROOT / "data" / "dse.db")))
    ap.add_argument("--models", nargs="+", required=True, help="model ids, or research:final pairs")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--budget", type=float, default=1.0, help="total USD for the whole benchmark")
    ap.add_argument("--max-steps", type=int, default=settings.FUND_MANAGER_MAX_STEPS)
    ap.add_argument("--model-url", default=os.getenv("MODEL_URL", ""), help="model service for the AI probabilities (optional)")
    ap.add_argument("--json", help="also write the results to this file")
    a = ap.parse_args()
    if not (settings.LLM_API_KEY and settings.LLM_BASE_URL):
        print("set LLM_API_KEY and LLM_BASE_URL in the environment", file=sys.stderr)
        return 2

    conn = get_connection(a.db)
    init_db(conn)
    predictor = ModelClient(a.model_url).predict if a.model_url else None
    cfg = get_config()
    base_ctx = ToolContext(conn, predictor, settings.DEFAULT_CAPITAL, cfg)
    signals = base_ctx.signals()  # one scan, shared by every run
    print(f"data as of {fm.repo.last_daily_date(conn)}; {len(signals)} signals; budget ${a.budget:.2f}", file=sys.stderr)

    spent, rows = 0.0, []
    for spec in a.models:
        research, _, final = spec.partition(":")
        final = final or research
        for rep_i in range(a.repeats):
            left = a.budget - spent
            if left <= 0.02:
                rows.append({"spec": spec, "repeat": rep_i + 1, "status": "skipped (budget)"})
                continue
            base = OpenAICompatibleClient(settings.LLM_BASE_URL, settings.LLM_API_KEY, final, timeout=settings.LLM_TIMEOUT_S)
            client = Recorder(ModelRouter(base, final, research))  # no fallbacks: measure exactly this model
            limits = fm.Limits.from_settings(settings)
            limits.max_steps, limits.max_cost_usd = a.max_steps, min(limits.max_cost_usd, left)
            ctx = ToolContext(conn, predictor, settings.DEFAULT_CAPITAL, cfg)
            ctx._signals = signals
            t0 = time.perf_counter()
            try:
                out = fm.run_agent(ctx, client, limits)
            except LLMError as exc:
                out = {"status": "failed", "error": str(exc), "usage": {}, "trace": []}
            seen = json.dumps(client.last_messages, default=str)
            u = out.get("usage") or {}
            spent += u.get("cost_usd", 0.0)
            row = {
                "spec": spec,
                "repeat": rep_i + 1,
                "status": out["status"],
                "error": (out.get("error") or "")[:160],
                "picks": [p["symbol"] for p in (out.get("report") or {}).get("picks", [])],
                "steps": u.get("steps", 0),
                "tool_calls": sum(1 for t in out.get("trace", []) if t.get("tool") != "submit_report"),
                "cost_usd": round(u.get("cost_usd", 0.0), 4),
                "seconds": round(time.perf_counter() - t0, 1),
                "tokens": u.get("prompt_tokens", 0) + u.get("completion_tokens", 0),
                **(score(out, seen) if out["status"] in ("ok", "no_candidate") else {"score": 0}),
            }
            print(json.dumps(row), file=sys.stderr)
            row["report"] = out.get("report")  # in the --json file only, for reading the reports side by side
            rows.append(row)

    summary = []
    for spec in a.models:
        rs = [r for r in rows if r["spec"] == spec and "cost_usd" in r]  # skipped runs have no cost
        if not rs:
            continue
        sets = [set(r.get("picks") or []) for r in rs]
        pairs = [(x, y) for i, x in enumerate(sets) for y in sets[i + 1 :]]
        cons = sum(len(x & y) / len(x | y) if x | y else 1.0 for x, y in pairs) / len(pairs) if pairs else None
        avg = lambda k: sum(r.get(k, 0) for r in rs) / len(rs)  # noqa: E731
        summary.append(
            {
                "spec": spec,
                "runs": len(rs),
                "ok_runs": sum(r["status"] in ("ok", "no_candidate") for r in rs),
                "score": round(avg("score"), 1),
                "cost_usd": round(avg("cost_usd"), 4),
                "seconds": round(avg("seconds"), 1),
                "consistency": None if cons is None else round(cons, 2),
                "score_per_dollar": round(avg("score") / avg("cost_usd"), 0) if avg("cost_usd") else None,
            }
        )
    print("| Model (research:final) | Runs | Score /100 | Cost per run (USD) | Seconds | Consistency | Score per $ |")
    print("|---|---|---|---|---|---|---|")
    for s in summary:
        cons = "-" if s["consistency"] is None else s["consistency"]
        print(
            f"| {s['spec']} | {s['ok_runs']}/{s['runs']} | {s['score']} | {s['cost_usd']} | {s['seconds']} | {cons} | {s['score_per_dollar']} |"
        )
    print(f"\ntotal spent: ${spent:.4f}")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump({"rows": rows, "summary": summary, "spent_usd": spent}, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
