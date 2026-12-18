"""Strict walk-forward backtest of the ranking recipe over the most recent ~2 years.

For each block of RANK_RETRAIN_EVERY sessions, a model is selected and fitted (model.select_and_fit) on the
RANK_TRAIN_SESSIONS sessions that end PURGE_SESSIONS + 1 sessions before the block, then ranks every day of the block.
Nothing from the block or later reaches that fit, so every number below is out of sample.

Benchmarks: the equal-weighted and liquidity-weighted average next-session return of the liquid market (the DSEX
index is reported for the days it is stored; the daily update keeps it current from DSE's market summary), and RANK_RANDOM_TRIALS random
portfolios of the same size drawn each day from the same eligible shares."""

from __future__ import annotations

import logging
from collections.abc import Callable

import numpy as np
import pandas as pd

from . import config
from .model import RankModel, daily_ic, select_and_fit, turnover_cost

log = logging.getLogger("backend.ranking")


def folds(days: list[str], sessions: int, train_sessions: int, every: int) -> list[tuple[list[str], list[str]]]:
    """[(training days, test days)], test blocks covering the last `sessions` days in order."""
    start = max(len(days) - sessions, 1)
    out = []
    for i in range(start, len(days), every):
        hi = i - config.PURGE_SESSIONS
        lo = max(0, hi - train_sessions)
        if hi - lo < 120:
            continue
        out.append((days[lo:hi], days[i : i + every]))
    return out


def run(
    panel: pd.DataFrame,
    sessions: int | None = None,
    train_sessions: int | None = None,
    every: int | None = None,
    fast: bool = False,
    progress: Callable[[str], None] | None = None,
    dsex: pd.Series | None = None,
) -> dict:
    """panel: features.add_targets(features.build_panel(...)). Returns summary, daily rows, picks and fold models."""
    sessions = sessions or config.RANK_BACKTEST_SESSIONS
    train_sessions = train_sessions or config.RANK_TRAIN_SESSIONS
    every = every or config.RANK_RETRAIN_EVERY
    labelled = sorted(panel.loc[panel["fwd_ret"].notna(), "date"].unique())
    plan = folds(labelled, sessions, train_sessions, every)
    if not plan:
        raise ValueError("not enough history for a walk-forward backtest")
    picks, ics, fold_info, ranked_days = [], [], [], []
    for k, (train_days, test_days) in enumerate(plan, 1):
        if progress:
            progress(f"fold {k}/{len(plan)}: training on {train_days[0]}..{train_days[-1]}, testing {test_days[0]}..{test_days[-1]}")
        model = select_and_fit(panel[panel["date"].isin(set(train_days))], fast=fast)
        fold_info.append(
            {"fold": k, "train_from": train_days[0], "train_to": train_days[-1], "test_from": test_days[0], "test_to": test_days[-1]}
            | model.describe()
        )
        test = panel[panel["date"].isin(set(test_days))]
        for d, day in test.groupby("date"):
            top = model.rank_day(day, config.RANK_TOP_N)
            if top.empty:
                continue
            top = top.assign(liquidity_mn=model.liquidity_mn)
            picks.append(
                top[
                    [
                        "date",
                        "rank",
                        "symbol",
                        "score",
                        "pct",
                        "p_beat",
                        "p_up",
                        "high_confidence",
                        "fwd_ret",
                        "fwd_open_ret",
                        "next_traded",
                        "liquidity_mn",
                    ]
                ]
            )
            lab = day[day["in_train"]]
            if len(lab) > 5:
                ic = daily_ic(lab["date"], model.score(lab), lab["excess"].to_numpy())
                ics.append(ic)
            ranked_days.append(d)
    picks_df = pd.concat(picks, ignore_index=True)
    ic_s = pd.concat(ics) if ics else pd.Series(dtype=float)
    daily, summary = evaluate(panel, picks_df, ic_s, dsex=dsex)
    summary["folds"] = len(plan)
    summary["train_sessions"], summary["retrain_every"] = train_sessions, every
    return {"summary": summary, "daily": daily, "picks": picks_df, "folds": fold_info}


def _max_drawdown(r: pd.Series) -> float:
    curve = (1 + r.fillna(0)).cumprod()
    return float((curve / curve.cummax() - 1).min()) if len(curve) else 0.0


def _random_portfolios(panel: pd.DataFrame, picks: pd.DataFrame, n: int, trials: int, seed: int) -> np.ndarray:
    """Average daily return of `trials` strategies that pick n shares at random each day from the eligible shares."""
    from .model import eligible

    rng = np.random.default_rng(seed)
    liq = picks.groupby("date")["liquidity_mn"].first()
    total = np.zeros(trials)
    days = 0
    for d, day in panel[panel["date"].isin(set(liq.index))].groupby("date"):
        el = day[eligible(day, float(liq[d])).to_numpy() & day["fwd_ret"].notna().to_numpy()]["fwd_ret"].to_numpy()
        if len(el) < n:
            continue
        idx = rng.random((trials, len(el))).argsort(axis=1)[:, :n]
        total += el[idx].mean(axis=1)
        days += 1
    return total / max(days, 1)


def evaluate(panel: pd.DataFrame, picks: pd.DataFrame, ic: pd.Series, dsex: pd.Series | None = None) -> tuple[pd.DataFrame, dict]:
    """Daily rows and the summary of a set of daily picks against the benchmarks (used by the backtest and the live
    track record alike)."""
    cost = config.RANK_COST_PER_SIDE_PCT / 100
    market = panel[panel["in_train"]] if "in_train" in panel else panel
    mkt = market.groupby("date")["fwd_ret"].mean().rename("market_ret")
    w = market["value_20"].clip(lower=0)
    mkt_vw = (market["fwd_ret"] * w).groupby(market["date"]).sum() / w.groupby(market["date"]).sum()
    top10_cut = market.groupby("date")["fwd_ret"].quantile(0.9)
    picks = picks[picks["fwd_ret"].notna()].copy()
    picks["beat"] = picks["fwd_ret"] > picks["date"].map(mkt)
    picks["up"] = picks["fwd_ret"] > 0
    picks["top_decile"] = picks["fwd_ret"] >= picks["date"].map(top10_cut)
    g = picks.groupby("date")
    daily = pd.DataFrame(
        {
            "top_ret": g["fwd_ret"].mean(),
            "top_open_ret": g["fwd_open_ret"].mean(),
            "n_picks": g.size(),
            "hits": g["beat"].sum(),
            "ups": g["up"].sum(),
        }
    )
    daily["market_ret"] = mkt.reindex(daily.index)
    daily["market_vw_ret"] = mkt_vw.reindex(daily.index)
    daily["excess"] = daily["top_ret"] - daily["market_ret"]
    daily["turnover_cost"] = turnover_cost(picks, cost).reindex(daily.index).fillna(0)
    daily["net_ret"] = daily["top_ret"] - daily["turnover_cost"]
    daily["net_excess"] = daily["net_ret"] - daily["market_ret"]
    daily["ic"] = ic.reindex(daily.index)
    daily["dsex_ret"] = dsex.reindex(daily.index) if dsex is not None else np.nan
    daily = daily.reset_index(names="date")

    n = len(daily)
    ex = daily["excess"].to_numpy()
    rng = np.random.default_rng(config.RANK_SEED)
    boot = rng.choice(ex, size=(1000, n), replace=True).mean(axis=1) if n else np.array([np.nan])
    rand = _random_portfolios(panel, picks, config.RANK_TOP_N, config.RANK_RANDOM_TRIALS, config.RANK_SEED) if n else np.array([np.nan])
    el_base_beat, el_base_up = _base_rates(panel, picks, mkt)
    hc = picks[picks["high_confidence"].astype(bool)] if "high_confidence" in picks else picks.iloc[0:0]
    ic_v = daily["ic"].dropna()
    turnover = (daily["turnover_cost"] / (2 * cost)).iloc[1:] if cost > 0 else pd.Series(dtype=float)
    top_mean = float(daily["top_ret"].mean()) if n else float("nan")
    dsex_days = daily["dsex_ret"].notna()
    summary = {
        "from": daily["date"].min() if n else None,
        "to": daily["date"].max() if n else None,
        "days": n,
        "picks": int(len(picks)),
        "cost_per_side_pct": config.RANK_COST_PER_SIDE_PCT,
        "top_n": config.RANK_TOP_N,
        "mean_top_ret": top_mean,
        "mean_market_ret": float(daily["market_ret"].mean()) if n else None,
        "mean_market_vw_ret": float(daily["market_vw_ret"].mean()) if n else None,
        "mean_excess": float(ex.mean()) if n else None,
        "excess_ci95": [float(np.nanpercentile(boot, 2.5)), float(np.nanpercentile(boot, 97.5))] if n else None,
        "excess_t": float(ex.mean() / (ex.std(ddof=1) / np.sqrt(n))) if n > 2 and ex.std() > 0 else None,
        "mean_net_ret": float(daily["net_ret"].mean()) if n else None,
        "mean_net_excess": float(daily["net_excess"].mean()) if n else None,
        "mean_open_entry_ret": float(daily["top_open_ret"].mean()) if n else None,
        "hit_rate_beat_market": float(picks["beat"].mean()) if len(picks) else None,
        "base_rate_beat_market": el_base_beat,
        "hit_rate_up": float(picks["up"].mean()) if len(picks) else None,
        "base_rate_up": el_base_up,
        "precision_top_decile": float(picks["top_decile"].mean()) if len(picks) else None,
        "days_beating_market": float((daily["excess"] > 0).mean()) if n else None,
        "rank_ic_mean": float(ic_v.mean()) if len(ic_v) else None,
        "rank_ic_t": float(ic_v.mean() / (ic_v.std(ddof=1) / np.sqrt(len(ic_v)))) if len(ic_v) > 2 and ic_v.std() > 0 else None,
        "rank_ic_positive_days": float((ic_v > 0).mean()) if len(ic_v) else None,
        "avg_turnover": float(turnover.mean()) if len(turnover) else None,
        "cum_gross": float((1 + daily["top_ret"]).prod() - 1) if n else None,
        "cum_net": float((1 + daily["net_ret"]).prod() - 1) if n else None,
        "cum_market": float((1 + daily["market_ret"]).prod() - 1) if n else None,
        "max_drawdown_net": _max_drawdown(daily["net_ret"]) if n else None,
        "max_drawdown_market": _max_drawdown(daily["market_ret"]) if n else None,
        "random_mean": float(np.nanmean(rand)),
        "random_p05": float(np.nanpercentile(rand, 5)),
        "random_p95": float(np.nanpercentile(rand, 95)),
        "p_value_vs_random": float((np.sum(rand >= top_mean) + 1) / (len(rand) + 1)) if n else None,
        "high_conf_picks": int(len(hc)),
        "high_conf_hit_rate": float(hc["beat"].mean()) if len(hc) else None,
        "high_conf_mean_excess": float((hc["fwd_ret"] - hc["date"].map(mkt)).mean()) if len(hc) else None,
        "dsex_days": int(dsex_days.sum()),
        "mean_dsex_ret": float(daily.loc[dsex_days, "dsex_ret"].mean()) if dsex_days.any() else None,
        "mean_top_ret_on_dsex_days": float(daily.loc[dsex_days, "top_ret"].mean()) if dsex_days.any() else None,
    }
    summary["significant"] = bool(
        n >= 60 and summary["p_value_vs_random"] is not None and summary["p_value_vs_random"] < 0.05 and summary["excess_ci95"][0] > 0
    )
    summary["beats_baselines"] = bool(n and summary["mean_excess"] > 0 and top_mean > summary["random_mean"])
    return daily, summary


def _base_rates(panel: pd.DataFrame, picks: pd.DataFrame, mkt: pd.Series) -> tuple[float | None, float | None]:
    """How often a randomly chosen eligible share beat the market / rose, on the same days (the hit rates' yardstick)."""
    from .model import eligible

    liq = picks.groupby("date")["liquidity_mn"].first() if "liquidity_mn" in picks else None
    if liq is None or liq.empty:
        return None, None
    rows = []
    for d, day in panel[panel["date"].isin(set(liq.index))].groupby("date"):
        el = day[eligible(day, float(liq[d])).to_numpy() & day["fwd_ret"].notna().to_numpy()]
        rows.append(((el["fwd_ret"] > mkt.get(d, np.nan)).mean(), (el["fwd_ret"] > 0).mean()))
    if not rows:
        return None, None
    a = np.array(rows, dtype=float)
    return float(np.nanmean(a[:, 0])), float(np.nanmean(a[:, 1]))


def promote(candidate: dict, current: dict | None, cand_daily: pd.DataFrame, cur_daily: pd.DataFrame | None) -> tuple[bool, str]:
    """Promotion rule. A first model goes live even without a proven edge (flagged as such in the UI); a later one only
    if it beats the baselines out of sample AND did at least as well as the current model on the days both backtests
    cover (net of costs)."""
    if current is None:
        if candidate["beats_baselines"]:
            return True, "first model; beats the market average and random picks out of sample"
        return True, "first model; went live although it did NOT beat the baselines out of sample (no proven edge)"
    if not candidate["beats_baselines"]:
        return False, "kept the current model: the candidate did not beat the market average and random picks out of sample"
    if cur_daily is None or cur_daily.empty:
        return True, "beats the baselines; the current model has no stored backtest to compare with"
    common = cand_daily.merge(cur_daily, on="date", suffixes=("_new", "_cur"))
    if len(common) < 60:
        better = candidate["mean_net_excess"] >= (current.get("mean_net_excess") or -np.inf)
        why = f"{'beats' if better else 'does not beat'} the current model's net excess return ({len(common)} common days)"
        return bool(better), why
    new, cur = common["net_excess_new"].mean(), common["net_excess_cur"].mean()
    if new >= cur:
        return True, f"beats the baselines and the current model on {len(common)} common days (net excess {new:+.4%} vs {cur:+.4%} a day)"
    return False, f"kept the current model: it did better on {len(common)} common days (net excess {cur:+.4%} vs {new:+.4%} a day)"


def latest_fit(panel: pd.DataFrame, train_sessions: int | None = None, fast: bool = False) -> tuple[RankModel, list[str]]:
    """The production model: selected and fitted on the most recent labelled sessions (same procedure as one fold)."""
    labelled = sorted(panel.loc[panel["fwd_ret"].notna(), "date"].unique())
    days = labelled[-(train_sessions or config.RANK_TRAIN_SESSIONS) :]
    return select_and_fit(panel[panel["date"].isin(set(days))], fast=fast), days
