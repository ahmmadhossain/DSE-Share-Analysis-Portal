"""Static instrument metadata (sector, category, asset type) for DSE trading codes.

`data/dse_instruments.csv` was taken from the DSE website's live price snapshot (www.dse.com.bd) in December 2026.
The updater refreshes it from the same snapshot on every run, so this file only matters for offline first starts.
Asset types: EQ equity, MF mutual fund, CB corporate bond, DB debenture, GOVDBT treasury bond, INDEX market index."""

from __future__ import annotations

import csv
import re
from functools import lru_cache
from importlib import resources

INDEX_CODES = {"00DSEX": "DSEX index", "00DS30": "DS30 index", "00DSES": "DSES (Shariah) index", "00DSMEX": "DSMEX (SME) index"}
TBOND_RE = re.compile(r"^TB\d+Y\d{4}$")
NON_TRADABLE = {"INDEX", "GOVDBT", "CB", "DB"}  # kept for reference, never scanned for signals


@lru_cache(maxsize=1)
def seed_instruments() -> dict[str, dict]:
    text = resources.files("dse_core.data").joinpath("dse_instruments.csv").read_text(encoding="utf-8")
    return {r["symbol"]: r for r in csv.DictReader(text.splitlines())}


def classify(symbol: str) -> dict:
    """Best-known metadata for a code: seed file first, then name patterns (indices, treasury bonds)."""
    if symbol in INDEX_CODES:
        return {"sector": "Index", "category": None, "asset_type": "INDEX", "name": INDEX_CODES[symbol]}
    meta = seed_instruments().get(symbol)
    if meta:
        return {
            "sector": meta["sector"] or None,
            "category": meta["category"] or None,
            "asset_type": meta["asset_type"] or None,
            "name": None,
        }
    if TBOND_RE.match(symbol):
        return {"sector": "Treasury Bond", "category": None, "asset_type": "GOVDBT", "name": None}
    return {"sector": None, "category": None, "asset_type": None, "name": None}
