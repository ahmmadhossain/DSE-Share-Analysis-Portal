"""Train and evaluate the gradient-boosting models (walk-forward, purged, calibrated).

Targets (daily bars, see dse_core.labels):
  success  : +2 ATR reached before -1 ATR within 10 bars
  stop_hit : -1 ATR touched first within 10 bars
Baselines the model must beat: (1) constant base rate, (2) the rule-based score from the Modern Model Engine.
No random shuffling anywhere: folds are chronological and a `horizon`-bar gap separates train from test."""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score

from dse_core.config import get_config
from dse_core.db import get_connection
from dse_core.db import repository as repo
from dse_core.features import FEATURE_COLUMNS, build_features
from dse_core.labels import make_labels
from dse_core.memory import release_memory
from dse_core.scoring import rule_scores

log = logging.getLogger("model.training")
TARGETS = ("success", "stop_hit")
MIN_ROWS = 600
# Most recent daily bars per share used for training (DSE history starts in 2000; ~6 years keeps training to minutes
# and reflects the current market regime). Override with the TRAIN_MAX_BARS environment variable.
TRAIN_MAX_BARS = int(os.getenv("TRAIN_MAX_BARS", "1500"))


class NotEnoughData(RuntimeError):
    pass


def build_dataset(db_path: str, cfg: dict | None = None) -> tuple[pd.DataFrame, dict]:
    cfg = cfg or get_config()
    lab = cfg["label"]
    conn = get_connection(db_path)
    frames, synthetic, total = [], 0, 0
    try:
        for t in repo.list_tickers(conn, tradable_only=True):
            d = repo.fetch_ohlcv(conn, t["symbol"], "D").tail(TRAIN_MAX_BARS).reset_index(drop=True)
            if len(d) < 150:
                continue
            synthetic += int((d["source"] == "synthetic").sum())
            f = build_features(d, cfg)
            y = make_labels(d, lab["horizon_bars"], lab["target_atr"], lab["stop_atr"], cfg["atr_period"])
            part = f.astype("float32")  # float32 halves memory; plenty of precision for features
            part["rule_score"] = rule_scores(f, 0.0, 50.0, cfg["weights"])["total"].astype("float32")
            part[["success", "stop_hit"]] = y[["success", "stop_hit"]].astype("float32")
            part["symbol"], part["date"] = t["symbol"], d["datetime"]
            # drop unusable rows per share, before concatenating, so the big frame is only built once
            part = part.dropna(subset=FEATURE_COLUMNS + ["success", "stop_hit", "rule_score"])
            total += len(f)
            if len(part):
                frames.append(part)
    finally:
        conn.close()
    if not frames:
        raise NotEnoughData("no ticker has >= 150 daily bars")
    n_symbols = len(frames)
    data = pd.concat(frames, ignore_index=True)
    del frames
    data["symbol"] = data["symbol"].astype("category")
    if len(data) < MIN_ROWS:
        raise NotEnoughData(f"only {len(data)} usable rows, need >= {MIN_ROWS}")
    data.sort_values("date", inplace=True, ignore_index=True)
    return data, {"synthetic_share": round(synthetic / max(total, 1), 3), "n_symbols": n_symbols}


def _logit(p):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return np.log(p / (1 - p)).reshape(-1, 1)


def fit_model(train: pd.DataFrame, target: str, horizon: int, seed: int = 0) -> dict:
    """Fit on the early 80% of dates, Platt-calibrate on the late 20% (separated by a `horizon`-date purge)."""
    dates = np.array(sorted(train["date"].unique()))
    cut = int(len(dates) * 0.8)
    fit_d, cal_d = set(dates[: max(cut - horizon, 1)]), set(dates[cut:])
    fit, cal = train[train["date"].isin(fit_d)], train[train["date"].isin(cal_d)]
    model = HistGradientBoostingClassifier(
        max_depth=3, learning_rate=0.05, max_iter=200, l2_regularization=1.0, min_samples_leaf=40, random_state=seed
    )
    model.fit(fit[FEATURE_COLUMNS], fit[target])
    calibrator = None
    if cal[target].nunique() == 2:
        calibrator = LogisticRegression().fit(_logit(model.predict_proba(cal[FEATURE_COLUMNS])[:, 1]), cal[target])
    return {"model": model, "calibrator": calibrator, "base_rate": float(train[target].mean())}


def predict_proba(bundle: dict, X: pd.DataFrame) -> np.ndarray:
    raw = bundle["model"].predict_proba(X[FEATURE_COLUMNS])[:, 1]
    return bundle["calibrator"].predict_proba(_logit(raw))[:, 1] if bundle["calibrator"] is not None else raw


def _metrics(y, p) -> dict:
    y = np.asarray(y)
    both = len(np.unique(y)) == 2
    top = max(int(len(p) * 0.1), 1)
    order = np.argsort(-np.asarray(p))[:top]
    return {
        "auc": float(roc_auc_score(y, p)) if both else None,
        "brier": float(brier_score_loss(y, np.clip(p, 0, 1))),
        "log_loss": float(log_loss(y, np.clip(p, 1e-4, 1 - 1e-4), labels=[0, 1])),
        "precision_top10pct": float(y[order].mean()),
    }


def _mean(folds: list[dict], key: str) -> dict:
    out = {}
    for m in folds[0][key]:
        vals = [f[key][m] for f in folds if f[key][m] is not None]
        out[m] = round(float(np.mean(vals)), 4) if vals else None
    return out


def walk_forward(data: pd.DataFrame, target: str, horizon: int, n_folds: int = 4) -> dict:
    dates = np.array(sorted(data["date"].unique()))
    start = int(len(dates) * 0.5)
    edges = np.linspace(start, len(dates), n_folds + 1).astype(int)
    folds, oof = [], []
    for k in range(n_folds):
        test_d = set(dates[edges[k] : edges[k + 1]])
        train_d = set(dates[: max(edges[k] - horizon, 0)])  # purge gap before the test window
        tr, te = data[data["date"].isin(train_d)], data[data["date"].isin(test_d)]
        if len(tr) < 300 or len(te) < 50:
            continue
        b = fit_model(tr, target, horizon)
        p = predict_proba(b, te)
        const = np.full(len(te), b["base_rate"])
        rule = te["rule_score"].to_numpy() / 100.0
        folds.append(
            {
                "fold": k + 1,
                "train_rows": len(tr),
                "test_rows": len(te),
                "test_from": str(min(test_d)),
                "test_to": str(max(test_d)),
                "test_base_rate": round(float(te[target].mean()), 4),
                "model": _metrics(te[target], p),
                "rule_baseline": _metrics(te[target], rule),
                "constant_baseline": _metrics(te[target], const),
            }
        )
        oof.append(pd.DataFrame({"symbol": te["symbol"].to_numpy(), "date": te["date"].to_numpy(), "p": p, "label": te[target].to_numpy()}))
    if not folds:
        raise NotEnoughData("not enough history for walk-forward folds")
    oof_df = pd.concat(oof)
    wrong = oof_df[oof_df["label"] == 0].nlargest(5, "p")
    return {
        "folds": folds,
        "mean": {k: _mean(folds, k) for k in ("model", "rule_baseline", "constant_baseline")},
        "failure_cases": [
            {"symbol": r.symbol, "date": str(r.date), "predicted_probability": round(float(r.p), 3), "actual": int(r.label)}
            for r in wrong.itertuples()
        ],
    }


def passes_gate(mean: dict) -> bool:
    """AI may influence signals only if, out-of-sample, it beats the constant baseline on Brier AND has AUC >= 0.55."""
    m, c = mean["model"], mean["constant_baseline"]
    return bool(m["auc"] is not None and m["auc"] >= 0.55 and m["brier"] < c["brier"])


def train(db_path: str, out_dir: str, seed: int = 0) -> dict:
    cfg = get_config()
    horizon = cfg["label"]["horizon_bars"]
    data, meta = build_dataset(db_path, cfg)
    report = {
        "version": datetime.now(UTC).strftime("%Y%m%d%H%M%S"),
        "trained_at": datetime.now(UTC).isoformat(),
        "n_rows": int(len(data)),
        "date_from": str(data["date"].min()),
        "date_to": str(data["date"].max()),
        "label": cfg["label"],
        "features": FEATURE_COLUMNS,
        **meta,
        "targets": {},
    }
    artifact = {"version": report["version"], "features": FEATURE_COLUMNS, "bundles": {}}
    for tgt in TARGETS:
        report["targets"][tgt] = {"base_rate": round(float(data[tgt].mean()), 4), **walk_forward(data, tgt, horizon)}
        report["targets"][tgt]["passes_gate"] = passes_gate(report["targets"][tgt]["mean"])
        artifact["bundles"][tgt] = fit_model(data, tgt, horizon, seed)
        artifact["bundles"][tgt]["trusted"] = report["targets"][tgt]["passes_gate"]
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    joblib.dump(artifact, out / "model.joblib")
    (out / "metrics.json").write_text(json.dumps(report, indent=2))
    log.info("trained model %s on %d rows (synthetic share %.0f%%)", report["version"], len(data), 100 * meta["synthetic_share"])
    del data, artifact
    release_memory()
    return report
