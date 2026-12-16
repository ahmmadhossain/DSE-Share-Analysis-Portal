"""Write engine outputs to the computed tables (leaf tables, so INSERT OR REPLACE is safe)."""

from __future__ import annotations

import json
import sqlite3

import pandas as pd


def _n(x):
    """NaN/NA -> None and numpy scalars -> python scalars, so sqlite3 can bind them."""
    if x is None or (not isinstance(x, (list, dict, str)) and pd.isna(x)):
        return None
    return x.item() if hasattr(x, "item") else x


def persist_timeframe(conn: sqlite3.Connection, symbol: str, tf: str, res: dict, scored: dict, weights_version: str, cfg: dict) -> None:
    df, ind = res["df"], res["ind"]
    dts = df["datetime"].astype(str).tolist()
    c = cfg
    rows_rsi, rows_macd, rows_mfi, rows_vol = [], [], [], []
    for i, r in enumerate(ind.itertuples(index=False)):
        if pd.notna(r.rsi):
            rows_rsi.append((symbol, tf, dts[i], c["rsi"]["period"], _n(r.rsi), _n(r.rsi_slope), _n(r.rsi_zone)))
        if pd.notna(r.macd_signal):
            rows_macd.append(
                (
                    symbol,
                    tf,
                    dts[i],
                    c["macd"]["fast"],
                    c["macd"]["slow"],
                    c["macd"]["signal"],
                    _n(r.macd),
                    _n(r.macd_signal),
                    _n(r.macd_hist),
                    _n(r.macd_cross),
                    _n(r.macd_regime),
                )
            )
        if pd.notna(r.mfi):
            rows_mfi.append((symbol, tf, dts[i], c["mfi"]["period"], _n(r.mfi), _n(r.flow_state)))
        if pd.notna(r.volume_ma):
            rows_vol.append(
                (symbol, tf, dts[i], c["volume"]["ma_period"], _n(r.volume_ma), _n(r.rel_volume), _n(r.vol_confirm), _n(r.vol_divergence))
            )
    conn.executemany(
        "INSERT OR REPLACE INTO indicator_rsi (symbol,timeframe,datetime,period,rsi,rsi_slope,zone) VALUES (?,?,?,?,?,?,?)", rows_rsi
    )
    conn.executemany(
        "INSERT OR REPLACE INTO indicator_macd (symbol,timeframe,datetime,fast,slow,signal_period,macd,signal,histogram,cross_event,zero_regime) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        rows_macd,
    )
    conn.executemany(
        "INSERT OR REPLACE INTO indicator_money_flow (symbol,timeframe,datetime,period,mfi,flow_state) VALUES (?,?,?,?,?,?)", rows_mfi
    )
    conn.executemany(
        "INSERT OR REPLACE INTO indicator_volume (symbol,timeframe,datetime,ma_period,volume_ma,relative_volume,confirmation_flag,divergence_flag) VALUES (?,?,?,?,?,?,?,?)",
        rows_vol,
    )

    window = c["structure"]["pivot_window"]
    st = res["state"]
    sw_rows = []
    for k, s in enumerate(res["swings"].itertuples(index=False)):
        sw_rows.append((symbol, tf, s.datetime, s.swing_type, float(s.price), _n(s.classification), 0, None, window))
    if sw_rows and st["bos"]:  # attach the fresh BOS to the newest swing row
        last = list(sw_rows[-1])
        last[7] = st["bos"]
        sw_rows[-1] = tuple(last)
    conn.executemany(
        "INSERT OR REPLACE INTO market_structure (symbol,timeframe,datetime,swing_type,price,classification,wick_rejection,bos_event,pivot_window) VALUES (?,?,?,?,?,?,?,?,?)",
        sw_rows,
    )

    a = res["anchor"]
    if a:
        lv = res["levels"].iloc[-1]
        low_dt, high_dt = dts[int(lv["last_low_idx"])], dts[int(lv["last_high_idx"])]
        conn.executemany(
            "INSERT OR REPLACE INTO fibonacci_levels (symbol,timeframe,anchor_low_dt,anchor_low,anchor_high_dt,anchor_high,direction,kind,ratio,price,confluence_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    symbol,
                    tf,
                    low_dt,
                    a["low"],
                    high_dt,
                    a["high"],
                    a["direction"],
                    f["kind"],
                    f["ratio"],
                    float(f["price"]),
                    json.dumps({"in_zone": True})
                    if res["zone"] and res["zone"]["ratio"] == f["ratio"] and f["kind"] == "retracement"
                    else None,
                )
                for f in res["fib"]
            ],
        )

    last_dt = dts[-1]
    conn.executemany(
        "INSERT OR REPLACE INTO trading_model_signals (symbol,model_name,timeframe_used,datetime,detected_setup,bias,key_levels_json,confidence,rationale_tags) VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (
                symbol,
                m.model_name,
                tf,
                last_dt,
                int(m.detected_setup),
                m.bias,
                json.dumps(m.key_levels),
                m.confidence,
                json.dumps(m.rationale_tags),
            )
            for m in res["models"]
        ],
    )
    comp = scored["components"]
    conn.execute(
        "INSERT OR REPLACE INTO modern_model_outputs (symbol,timeframe,datetime,trend_score,momentum_score,flow_score,volume_score,fib_confluence_score,model_score,risk_penalty,final_score,action_classification,confidence,explanation_tags,weights_version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            symbol,
            tf,
            last_dt,
            comp["trend"],
            comp["momentum"],
            comp["flow"],
            comp["volume"],
            comp["fib_confluence"],
            comp["trading_models"],
            scored["risk_penalty"],
            scored["final_score"],
            scored["action"],
            scored["confidence"],
            json.dumps(scored["risk_flags"]),
            weights_version,
        ),
    )


def persist_signal(conn: sqlite3.Connection, symbol: str, result: dict) -> None:
    p, ai = result["plan"], result["ai"] or {}
    conn.execute(
        "INSERT OR REPLACE INTO final_signals (symbol,datetime,context_timeframe,action,score,confidence_rule,confidence,ai_p_success,ai_p_stop,alignment_json,entry_price,stop_loss,targets_json,position_size,risk_reward,risk_score,risk_flags,why_tags) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            symbol,
            result["as_of"],
            result["context_timeframe"],
            result["action"],
            result["score"],
            result["confidence_rule"],
            result["confidence"],
            ai.get("p_success"),
            ai.get("p_stop"),
            json.dumps(result["alignment"]),
            p["entry"],
            p["stop_loss"],
            json.dumps(p["targets"]),
            p["position_size"],
            p["risk_reward"],
            p["risk_score"],
            json.dumps(p["risk_flags"]),
            json.dumps(result["why"]),
        ),
    )
