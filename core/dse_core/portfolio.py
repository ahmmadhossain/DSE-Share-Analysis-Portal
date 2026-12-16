"""Portfolio Engine: rank candidates, allocate under caps, report constraint alerts."""

from __future__ import annotations

import math


def quality(sig: dict) -> float:
    """Risk-adjusted quality used for ranking: score x confidence, discounted by risk score."""
    return sig["score"] * (sig["confidence"] / 100) * (1 - sig["risk_score"] / 200)


def rank(signals: list[dict]) -> list[dict]:
    ranked = [{**s, "quality": round(quality(s), 2)} for s in signals]
    ranked.sort(key=lambda s: s["quality"], reverse=True)
    for i, s in enumerate(ranked, 1):
        s["rank"] = i
    return ranked


def _cap_weights(raw: list[float], cap: float) -> list[float]:
    """Water-filling: clip weights above cap, redistribute excess to uncapped names; leftover stays cash."""
    w = [x / sum(raw) for x in raw]
    capped = [False] * len(w)
    for _ in range(len(w) + 1):
        excess = sum(max(0.0, x - cap) for x, c in zip(w, capped) if not c)
        if excess <= 1e-12:
            break
        for i, x in enumerate(w):
            if not capped[i] and x > cap:
                w[i], capped[i] = cap, True
        free = [i for i in range(len(w)) if not capped[i]]
        if not free:
            break
        base = sum(w[i] for i in free)
        for i in free:
            w[i] += excess * (w[i] / base if base else 1 / len(free))
    return [min(x, cap) for x in w]


def plan(signals: list[dict], capital: float, cfg: dict) -> dict:
    p = cfg["portfolio"]
    alerts: list[dict] = []
    buys = [s for s in signals if s["action"] == "Buy"]
    ranked = rank(buys)
    chosen = ranked[: p["max_holdings"]]
    if len(buys) > p["max_holdings"]:
        alerts.append({"type": "max_holdings", "message": f"{len(buys)} Buy candidates; keeping the top {p['max_holdings']}."})
    if not chosen:
        return {
            "capital": capital,
            "allocations": [],
            "ranked": ranked,
            "cash": capital,
            "alerts": [{"type": "no_candidates", "message": "No Buy signals right now; stay in cash or review the Watchlist."}],
            "risk_summary": {"total_risk_bdt": 0.0, "total_risk_pct": 0.0, "invested_pct": 0.0},
        }

    raw = [max(c["confidence"], 1.0) for c in chosen] if p["allocation_mode"] == "confidence_weighted" else [1.0] * len(chosen)
    cap = p["max_position_pct"] / 100
    weights = _cap_weights(raw, cap)
    # sector cap: scale down the weights of an over-limit sector proportionally
    by_sector: dict[str, float] = {}
    for c, w in zip(chosen, weights):
        by_sector[c.get("sector") or "Unknown"] = by_sector.get(c.get("sector") or "Unknown", 0) + w
    for sector, tot in by_sector.items():
        if tot > p["max_sector_pct"] / 100 + 1e-9:
            scale = (p["max_sector_pct"] / 100) / tot
            weights = [w * scale if (c.get("sector") or "Unknown") == sector else w for c, w in zip(chosen, weights)]
            alerts.append({"type": "sector_cap", "message": f"Sector '{sector}' limited to {p['max_sector_pct']:.0f}% of capital."})
    if all(abs(w - cap) < 1e-9 for w in weights) and len(chosen) * cap < 1:
        alerts.append(
            {
                "type": "position_cap_binding",
                "message": f"Every position is at the {p['max_position_pct']:.0f}% cap; the rest stays in cash.",
            }
        )

    allocations, invested, total_risk = [], 0.0, 0.0
    for c, w in zip(chosen, weights):
        amount = capital * w
        qty = int(math.floor(amount / c["entry"]))
        spend = qty * c["entry"]
        invested += spend
        total_risk += qty * (c["entry"] - c["stop_loss"])
        allocations.append(
            {
                "symbol": c["symbol"],
                "sector": c.get("sector"),
                "rank": c["rank"],
                "weight_pct": round(w * 100, 2),
                "amount_bdt": round(spend, 2),
                "quantity": qty,
                "entry": c["entry"],
                "stop_loss": c["stop_loss"],
                "targets": c["targets"],
                "risk_score": c["risk_score"],
                "confidence": c["confidence"],
            }
        )
    return {
        "capital": capital,
        "allocations": allocations,
        "ranked": ranked,
        "cash": round(capital - invested, 2),
        "alerts": alerts,
        "risk_summary": {
            "total_risk_bdt": round(total_risk, 2),
            "total_risk_pct": round(100 * total_risk / capital, 2),
            "invested_pct": round(100 * invested / capital, 2),
        },
    }
