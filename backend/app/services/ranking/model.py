"""The ranking models, their nested selection, probability calibration and per-pick reasons.

Two model families, both trained on the cross-sectional percentile of the next-session return (so they learn the
ORDER of shares within a day, not the market's direction):
  * ridge: a regularised linear model on the shares' within-day percentile ranks (stable, easy to explain);
  * hgb: scikit-learn's histogram gradient boosting (the LightGBM algorithm, without the extra native dependency) on the
    raw features, their ranks and the market regime, so it can learn interactions such as "momentum works in up-markets".
An ensemble averages the two within-day percentiles. Which family, hyperparameters, feature set, ensemble weight,
liquidity floor and confidence gate to use is chosen on a validation window that lies strictly before the data the
model is then used on (see `select_and_fit`)."""

from __future__ import annotations

import pickle  # nosec B403: only our own models, written by this module into our own database, are unpickled
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.isotonic import IsotonicRegression

from . import config
from . import features as F

RIDGE_SETS = {
    "price_volume": [f"{c}_xr" for c in F.RANKED if c not in F.NEWS_FEATURES],
    "price_volume_news": [f"{c}_xr" for c in F.RANKED],
}


# --------------------------------------------------------------------------------------------- building blocks
class Ridge:
    """Closed-form ridge regression on centred percentile ranks (missing rank = 0.5, the middle)."""

    def __init__(self, alpha: float, cols: list[str]):
        self.alpha, self.cols = alpha, list(cols)
        self.coef: np.ndarray | None = None
        self.intercept = 0.0

    def _x(self, df: pd.DataFrame) -> np.ndarray:
        return df[self.cols].to_numpy(dtype=np.float64, na_value=0.5) - 0.5

    def fit(self, df: pd.DataFrame, y: np.ndarray) -> Ridge:
        x = np.nan_to_num(self._x(df), nan=0.0)
        a = x.T @ x + self.alpha * len(x) / 1000.0 * np.eye(x.shape[1])
        self.coef = np.linalg.solve(a, x.T @ (y - y.mean()))
        self.intercept = float(y.mean())
        return self

    def predict(self, df: pd.DataFrame) -> np.ndarray:
        return np.nan_to_num(self._x(df), nan=0.0) @ self.coef + self.intercept


class Booster:
    def __init__(self, name: str, params: dict, cols: list[str]):
        self.name, self.params, self.cols = name, dict(params), list(cols)
        self.model = HistGradientBoostingRegressor(**params, early_stopping=False, random_state=config.RANK_SEED)

    def fit(self, df: pd.DataFrame, y: np.ndarray) -> Booster:
        self.model.fit(df[self.cols].to_numpy(dtype=np.float32), y)
        return self

    def predict(self, df: pd.DataFrame) -> np.ndarray:
        return self.model.predict(df[self.cols].to_numpy(dtype=np.float32))


def day_pct(dates: pd.Series, values: np.ndarray) -> np.ndarray:
    """Within-day percentile (0..1] of each value."""
    return pd.Series(values, index=dates.index).groupby(dates.to_numpy()).rank(pct=True).to_numpy()


def daily_ic(dates: pd.Series, score: np.ndarray, outcome: np.ndarray) -> pd.Series:
    """Spearman rank correlation between score and outcome on each day."""
    d = pd.DataFrame({"date": dates.to_numpy(), "s": score, "o": outcome}).dropna()
    d["s"] = d.groupby("date")["s"].rank()
    d["o"] = d.groupby("date")["o"].rank()
    return d.groupby("date").apply(lambda g: g["s"].corr(g["o"]) if len(g) > 5 else np.nan, include_groups=False).dropna()


def eligible(df: pd.DataFrame, liquidity_mn: float) -> pd.Series:
    """Shares that may enter the Top 10: traded today, liquid, buyable (not locked at the upper limit), priced above
    RANK_MIN_PRICE, and not in an excluded category."""
    cat = df["category"].fillna("").astype(str).str.upper()
    return (
        (df["volume"] > 0)
        & (df["value_20"] >= liquidity_mn)
        & (df["limit_up"] < 0.5)
        & (df["close"] >= config.RANK_MIN_PRICE)
        & ~cat.isin(config.RANK_EXCLUDE_CATEGORIES)
    )


def pick_top(df: pd.DataFrame, score: np.ndarray, liquidity_mn: float, n: int) -> pd.DataFrame:
    """The n best-scored eligible shares of each day (ties broken by liquidity, then code)."""
    d = df.assign(score=score)[eligible(df, liquidity_mn)]
    d = d.sort_values(["date", "score", "value_20", "symbol"], ascending=[True, False, False, True])
    d["rank"] = d.groupby("date").cumcount() + 1
    return d[d["rank"] <= n]


def turnover_cost(picks: pd.DataFrame, cost_per_side: float) -> pd.Series:
    """Per day: share of the list replaced since the previous day x a round trip (first day: a full purchase)."""
    days = sorted(picks["date"].unique())
    sets = picks.groupby("date")["symbol"].apply(set)
    out, prev = {}, None
    for d in days:
        cur = sets[d]
        if prev is None:
            out[d] = cost_per_side
        else:
            changed = len(cur - prev) / max(len(cur), 1)
            out[d] = changed * 2 * cost_per_side
        prev = cur
    return pd.Series(out)


# --------------------------------------------------------------------------------------------- the fitted model
@dataclass
class RankModel:
    ridge: Ridge | None
    booster: Booster | None
    weight: float  # weight of the ridge percentile (1 = ridge only, 0 = gradient boosting only)
    liquidity_mn: float
    gate: float
    calib_beat: tuple[list[float], list[float]] = ((0.0, 1.0), (0.5, 0.5))
    calib_up: tuple[list[float], list[float]] = ((0.0, 1.0), (0.5, 0.5))
    choice: dict = field(default_factory=dict)

    @property
    def family(self) -> str:
        if self.ridge is not None and self.booster is not None:
            return f"ensemble({self.choice.get('ridge')}+{self.booster.name}, w={self.weight:g})"
        return self.choice.get("ridge") or (self.booster.name if self.booster else "none")

    def raw(self, df: pd.DataFrame) -> tuple[np.ndarray | None, np.ndarray | None]:
        return (self.ridge.predict(df) if self.ridge else None, self.booster.predict(df) if self.booster else None)

    def combine(self, dates: pd.Series, r: np.ndarray | None, b: np.ndarray | None) -> np.ndarray:
        if r is None:
            return day_pct(dates, b)
        if b is None:
            return day_pct(dates, r)
        return self.weight * day_pct(dates, r) + (1 - self.weight) * day_pct(dates, b)

    def score(self, df: pd.DataFrame) -> np.ndarray:
        return self.combine(df["date"], *self.raw(df))

    def probabilities(self, pct_among_eligible: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        xb, yb = self.calib_beat
        xu, yu = self.calib_up
        return np.interp(pct_among_eligible, xb, yb), np.interp(pct_among_eligible, xu, yu)

    def rank_day(self, day: pd.DataFrame, n: int) -> pd.DataFrame:
        """One day's Top n with score, percentile among eligible shares, probabilities and the gate flag."""
        s = self.score(day)
        ok = eligible(day, self.liquidity_mn).to_numpy()
        d = day.assign(score=s)[ok].copy()
        if d.empty:
            return d
        d["pct"] = d["score"].rank(pct=True)
        d["p_beat"], d["p_up"] = self.probabilities(d["pct"].to_numpy())
        d = d.sort_values(["score", "value_20", "symbol"], ascending=[False, False, True]).head(n)
        d["rank"] = np.arange(1, len(d) + 1)
        d["high_confidence"] = d["p_beat"] >= self.gate if self.gate > 0 else True
        return d

    def reasons(self, day: pd.DataFrame, picks: pd.DataFrame, k: int = 3) -> dict[str, list[dict]]:
        """Per pick: the features that raised (and lowered) its score most. Each feature (with its market rank) is set
        to the day's median and the change of the combined score is measured, in units of the day's score spread."""
        r0, b0 = self.raw(day)
        sd_r = np.nanstd(r0) if r0 is not None else 1.0
        sd_b = np.nanstd(b0) if b0 is not None else 1.0
        cols = set((self.ridge.cols if self.ridge else []) + (self.booster.cols if self.booster else []))
        groups = sorted({c[:-3] if c.endswith("_xr") else c for c in cols})
        sub = day.loc[picks.index]
        base_r = r0[day.index.get_indexer(picks.index)] if r0 is not None else None
        base_b = b0[day.index.get_indexer(picks.index)] if b0 is not None else None
        med = day[[c for c in day.columns if c in cols]].median(numeric_only=True)
        contrib = {}
        for g in groups:
            alt = sub.copy()
            for c in (g, f"{g}_xr"):
                if c in alt.columns and c in med.index:
                    alt[c] = med[c]
            rr, bb = self.raw(alt)
            delta = np.zeros(len(sub))
            if base_r is not None:
                delta += (self.weight if base_b is not None else 1.0) * (base_r - rr) / (sd_r or 1.0)
            if base_b is not None:
                delta += ((1 - self.weight) if base_r is not None else 1.0) * (base_b - bb) / (sd_b or 1.0)
            contrib[g] = delta
        out = {}
        for i, sym in enumerate(sub["symbol"]):
            items = sorted(((g, float(v[i])) for g, v in contrib.items()), key=lambda t: -abs(t[1]))
            pos = [t for t in items if t[1] > 0][:k]
            neg = [t for t in items if t[1] < 0][:1]
            row = sub.iloc[i]
            out[sym] = [
                {
                    "feature": g,
                    "label": F.label(g),
                    "effect": round(v, 3),
                    "value": None if pd.isna(row.get(g)) else round(float(row.get(g)), 4),
                    "market_pct": None if pd.isna(row.get(f"{g}_xr", np.nan)) else round(float(row.get(f"{g}_xr")) * 100, 1),
                }
                for g, v in pos + neg
            ]
        return out

    def dumps(self) -> bytes:
        return pickle.dumps(self, protocol=pickle.HIGHEST_PROTOCOL)

    @staticmethod
    def loads(blob: bytes) -> RankModel:
        return pickle.loads(blob)  # nosec B301: blob is a RankModel this module stored in our own database

    def describe(self) -> dict:
        return {
            "family": self.family,
            "ridge": self.choice.get("ridge"),
            "booster": self.booster.name if self.booster else None,
            "booster_params": self.booster.params if self.booster else None,
            "ridge_weight": self.weight if (self.ridge and self.booster) else None,
            "liquidity_floor_bdt_mn": self.liquidity_mn,
            "confidence_gate": self.gate,
            "validation": self.choice.get("validation"),
        }


# --------------------------------------------------------------------------------------------- selection
def _calibrate(pct: np.ndarray, hit: np.ndarray) -> tuple[list[float], list[float]]:
    ok = ~np.isnan(hit)
    if ok.sum() < 50:
        return [0.0, 1.0], [0.5, 0.5]
    iso = IsotonicRegression(y_min=0.01, y_max=0.99, out_of_bounds="clip").fit(pct[ok], hit[ok])
    grid = np.linspace(0, 1, 21)
    return [round(float(x), 4) for x in grid], [round(float(v), 4) for v in iso.predict(grid)]


def _split(dates: np.ndarray) -> tuple[set, set]:
    days = np.unique(dates)
    val = days[-config.VALIDATION_SESSIONS :]
    inner = days[: max(0, len(days) - config.VALIDATION_SESSIONS - config.PURGE_SESSIONS)]
    return set(inner), set(val)


def select_and_fit(train: pd.DataFrame, fast: bool = False) -> RankModel:
    """Choose and fit a model using ONLY `train` (rows with labels, all dated before the period it will rank).

    Inner split: fit every candidate on the older part, score them on the last VALIDATION_SESSIONS days (after a purge
    gap), pick the family/hyperparameters by mean daily rank IC, then the liquidity floor and confidence gate by the
    net excess return of the resulting Top N on the same window, calibrate probabilities there, and finally refit the
    chosen model on all of `train`. `fast` (tests) skips the larger booster."""
    lab = train[train["in_train"] & train["target"].notna()]
    inner_days, val_days = _split(lab["date"].to_numpy())
    inner = lab[lab["date"].isin(inner_days)]
    val_all = train[train["date"].isin(val_days)]
    val = val_all[val_all["in_train"] & val_all["target"].notna()]
    if inner["date"].nunique() < 60 or val["date"].nunique() < 20:
        raise ValueError("not enough history to train the ranking model (needs about a year of daily data)")
    y_inner = inner["target"].to_numpy()

    preds: dict[str, np.ndarray] = {}
    fitted: dict[str, object] = {}
    for set_name, cols in RIDGE_SETS.items():
        for alpha in config.RIDGE_ALPHAS:
            key = f"ridge_{set_name}_a{alpha:g}"
            m = Ridge(alpha, cols).fit(inner, y_inner)
            fitted[key], preds[key] = m, m.predict(val_all)
    variants = {k: v for k, v in config.HGB_VARIANTS.items() if not (fast and k == "hgb_large")}
    for name, params in variants.items():
        m = Booster(name, params, F.all_features()).fit(inner, y_inner)
        fitted[name], preds[name] = m, m.predict(val_all)

    lab_mask = (val_all["in_train"] & val_all["target"].notna()).to_numpy()
    vdates, vout = val_all["date"], val_all["excess"].to_numpy()

    def ic(score: np.ndarray) -> float:
        s = daily_ic(vdates[lab_mask], score[lab_mask], vout[lab_mask])
        return float(s.mean()) if len(s) else -1.0

    ridge_keys = [k for k in preds if k.startswith("ridge_")]
    best_ridge = max(ridge_keys, key=lambda k: ic(preds[k]))
    best_hgb = max(variants, key=lambda k: ic(preds[k]))
    cands = {best_ridge: (1.0, best_ridge, None), best_hgb: (0.0, None, best_hgb)}
    for w in config.ENSEMBLE_WEIGHTS:
        cands[f"ensemble_w{w:g}"] = (w, best_ridge, best_hgb)
    scored = {}
    for name, (w, rk, bk) in cands.items():
        r = day_pct(vdates, preds[rk]) if rk else None
        b = day_pct(vdates, preds[bk]) if bk else None
        s = r if b is None else b if r is None else w * r + (1 - w) * b
        scored[name] = (ic(s), s)
    choice = max(scored, key=lambda k: scored[k][0])
    w, rk, bk = cands[choice]
    score = scored[choice][1]

    # Liquidity floor: the one whose Top N earned the most over the day's average, net of trading costs.
    cost = config.RANK_COST_PER_SIDE_PCT / 100
    best_l, best_net = config.LIQUIDITY_CHOICES_MN[0], -np.inf
    day_mean = val_all[val_all["in_train"]].groupby("date")["fwd_ret"].mean()
    for liq in config.LIQUIDITY_CHOICES_MN:
        picks = pick_top(val_all, score, liq, config.RANK_TOP_N)
        if picks.empty:
            continue
        gross = picks.groupby("date")["fwd_ret"].mean() - day_mean.reindex(picks["date"].unique())
        net = float((gross - turnover_cost(picks, cost).reindex(gross.index)).mean())
        if net > best_net:
            best_l, best_net = liq, net

    # Calibration on the eligible universe of the validation window, then the confidence gate.
    el = val_all[eligible(val_all, best_l).to_numpy() & val_all["fwd_ret"].notna().to_numpy()]
    s_el = pd.Series(score, index=val_all.index).loc[el.index]
    pct = s_el.groupby(el["date"]).rank(pct=True).to_numpy()
    beat = (el["fwd_ret"] > el["date"].map(day_mean)).astype(float).to_numpy()
    up = (el["fwd_ret"] > 0).astype(float).to_numpy()
    calib_beat, calib_up = _calibrate(pct, beat), _calibrate(pct, up)
    p_beat = np.interp(pct, *calib_beat)
    top = el.assign(pct=pct, p_beat=p_beat, s=s_el.to_numpy())
    top = top.sort_values(["date", "s"], ascending=[True, False]).groupby("date").head(config.RANK_TOP_N)
    best_gate, best_gain = 0.0, float((top["fwd_ret"] - top["date"].map(day_mean)).mean())
    for g in config.GATE_CHOICES:
        if g <= 0:
            continue
        sel = top[top["p_beat"] >= g]
        if len(sel) < top["date"].nunique():  # fewer than one confident pick a day on average: too few to judge
            continue
        gain = float((sel["fwd_ret"] - sel["date"].map(day_mean)).mean())
        if gain > best_gain:
            best_gate, best_gain = g, gain

    # Refit the chosen pieces on all training rows.
    y_all = lab["target"].to_numpy()
    ridge = Ridge(fitted[rk].alpha, fitted[rk].cols).fit(lab, y_all) if rk else None
    booster = Booster(bk, variants[bk], F.all_features()).fit(lab, y_all) if bk else None
    return RankModel(
        ridge=ridge,
        booster=booster,
        weight=w,
        liquidity_mn=best_l,
        gate=best_gate,
        calib_beat=calib_beat,
        calib_up=calib_up,
        choice={
            "ridge": rk,
            "candidate": choice,
            "validation": {
                "from": min(val_days),
                "to": max(val_days),
                "ic": {k: round(v[0], 4) for k, v in scored.items()},
                "net_excess_top_n": round(best_net, 5) if np.isfinite(best_net) else None,
            },
        },
    )
