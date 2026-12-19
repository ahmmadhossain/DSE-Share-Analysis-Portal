"""Which share the Chart page opens on when the link names none: the category A share with the biggest percentage gain
in the latest session, taken from the cached price board (no extra query). Kept free of Streamlit so it can be tested."""

from __future__ import annotations

FALLBACK_SYMBOL = "GP"

# The price board request the Chart page makes: category A only, best change first. Shared with every visitor through
# api.market_get, so it costs one backend call per data version.
BOARD_PARAMS = {"category": ["A"], "sort": "change_pct", "order": "desc"}


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f  # NaN


def top_a_gainer(rows: list[dict] | None, symbols: list[str]) -> dict | None:
    """The category A row that traded in the latest session with the highest change %, among the shares the chart can
    show. Ties go to the higher traded value, then the code (A-Z). None when no category A share traded that session."""
    available = set(symbols)
    best, best_key = None, None
    for r in rows or []:
        if (r.get("category") or "").upper() != "A" or r.get("symbol") not in available:
            continue
        pct = _num(r.get("change_pct"))
        if pct is None or r.get("status") == "not_traded":
            continue
        key = (-pct, -(_num(r.get("value_mn")) or 0.0), r["symbol"])
        if best_key is None or key < best_key:
            best, best_key = r, key
    return best


def default_symbol(board: dict | None, symbols: list[str]) -> tuple[str | None, dict | None]:
    """(symbol to open, the price board row behind it or None). Falls back to GP, then to the first share listed."""
    pick = top_a_gainer((board or {}).get("rows"), symbols)
    if pick:
        return pick["symbol"], pick
    if FALLBACK_SYMBOL in symbols:
        return FALLBACK_SYMBOL, None
    return (symbols[0] if symbols else None), None


def pick_note(pick: dict, as_of: str | None, lang: str = "en") -> str:
    """One line saying which share was auto-picked and why, in English or Bengali."""
    pct = _num(pick.get("change_pct")) or 0.0
    day = (as_of or pick.get("last_date") or "")[:10]
    sym = pick["symbol"]
    if lang == "bn":
        if pct > 0:
            return f"স্বয়ংক্রিয়ভাবে বাছাই: {day} সেশনে এ ক্যাটাগরির সর্বোচ্চ উত্থান **{sym} {pct:+.2f}%**। অন্য শেয়ার দেখতে উপরের তালিকা থেকে বেছে নিন।"
        return f"স্বয়ংক্রিয়ভাবে বাছাই: {day} সেশনে এ ক্যাটাগরির কোনো শেয়ার বাড়েনি; সবচেয়ে ভালো ছিল **{sym} {pct:+.2f}%**।"
    if pct > 0:
        return f"Auto-picked: top A-category gainer on {day} is **{sym} {pct:+.2f}%**. Pick another share from the list above."
    return f"Auto-picked: no A-category share rose on {day}; the best performer was **{sym} {pct:+.2f}%**."
