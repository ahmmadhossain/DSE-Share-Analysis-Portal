"""Fibonacci Engine: retracement/extension levels from structure anchors, plus confluence checks."""

from __future__ import annotations


def fib_levels(low: float, high: float, direction: str, retracement: list[float], extension: list[float]) -> list[dict]:
    """direction 'up' = leg from low to high (retrace down, extend above high); 'down' = mirror."""
    rng = high - low
    out = []
    for r in retracement:
        out.append({"kind": "retracement", "ratio": r, "price": high - r * rng if direction == "up" else low + r * rng})
    for e in extension:
        out.append({"kind": "extension", "ratio": e, "price": low + e * rng if direction == "up" else high - e * rng})
    return out


def anchors(last: dict) -> dict | None:
    """Pick the latest confirmed swing low/high pair; direction by which pivot came last."""
    low, high = last.get("last_low"), last.get("last_high")
    if low is None or high is None or low != low or high != high or high <= low:
        return None
    direction = "up" if last["last_low_idx"] < last["last_high_idx"] else "down"
    return {"low": float(low), "high": float(high), "direction": direction}


def zone_hit(price: float, levels: list[dict], tolerance_pct: float) -> dict | None:
    """Nearest retracement level within tolerance of price, or None."""
    best = None
    for lv in levels:
        if lv["kind"] != "retracement":
            continue
        dist = abs(price - lv["price"]) / price * 100
        if dist <= tolerance_pct and (best is None or dist < best[0]):
            best = (dist, lv)
    return None if best is None else {**best[1], "distance_pct": round(best[0], 3)}
