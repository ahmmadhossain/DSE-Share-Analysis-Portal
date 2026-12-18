import bisect

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

UP, DOWN, NEUTRAL = "#1F7A5C", "#B23A3A", "#7A8A83"


def price_chart(chart: dict, fib: dict | None, plan: dict | None, show_plan: bool) -> go.Figure:
    c, ind = chart["candles"], chart["indicators"]
    x = c["datetime"]
    fig = make_subplots(
        rows=4,
        cols=1,
        shared_xaxes=True,
        row_heights=[0.5, 0.15, 0.175, 0.175],
        vertical_spacing=0.025,
        subplot_titles=("", "RSI", "MACD", "Money Flow (MFI)"),
    )
    fig.add_trace(
        go.Candlestick(
            x=x,
            open=c["open"],
            high=c["high"],
            low=c["low"],
            close=c["close"],
            name="Price",
            increasing_line_color=UP,
            decreasing_line_color=DOWN,
        ),
        row=1,
        col=1,
    )
    for key, color in (("ema20", "#C98A1B"), ("ema50", "#3B6EA5")):
        fig.add_trace(go.Scatter(x=x, y=ind[key], name=key.upper(), line=dict(width=1.2, color=color)), row=1, col=1)
    lows = [s for s in chart["swings"] if s["type"] == "swing_low"]
    highs = [s for s in chart["swings"] if s["type"] == "swing_high"]
    fig.add_trace(
        go.Scatter(
            x=[s["datetime"] for s in lows],
            y=[s["price"] for s in lows],
            mode="markers",
            name="Swing low",
            marker=dict(symbol="triangle-up", size=9, color=UP),
        ),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=[s["datetime"] for s in highs],
            y=[s["price"] for s in highs],
            mode="markers",
            name="Swing high",
            marker=dict(symbol="triangle-down", size=9, color=DOWN),
        ),
        row=1,
        col=1,
    )
    if fib and fib["levels"]:
        for lv in fib["levels"]:
            fig.add_hline(
                y=lv["price"],
                line=dict(width=0.8, dash="dot", color=NEUTRAL),
                row=1,
                col=1,
                annotation_text=f"{lv['kind'][:3]} {lv['ratio']}",
                annotation_position="right",
                annotation_font_size=9,
            )
    if show_plan and plan:
        fig.add_hline(
            y=plan["stop_loss"], line=dict(width=1.4, color=DOWN), row=1, col=1, annotation_text="stop", annotation_position="left"
        )
        for i, t in enumerate(plan["targets"], 1):
            fig.add_hline(y=t, line=dict(width=1.4, color=UP), row=1, col=1, annotation_text=f"target {i}", annotation_position="left")
    fig.add_trace(go.Scatter(x=x, y=ind["rsi"], name="RSI", line=dict(color="#6B4FA0", width=1.3)), row=2, col=1)
    for lvl in (30, 70):
        fig.add_hline(y=lvl, line=dict(width=0.7, dash="dash", color=NEUTRAL), row=2, col=1)
    fig.add_trace(go.Bar(x=x, y=ind["macd_hist"], name="Histogram", marker_color=NEUTRAL), row=3, col=1)
    fig.add_trace(go.Scatter(x=x, y=ind["macd"], name="MACD", line=dict(width=1.2, color="#3B6EA5")), row=3, col=1)
    fig.add_trace(go.Scatter(x=x, y=ind["macd_signal"], name="Signal", line=dict(width=1.2, color="#C98A1B")), row=3, col=1)
    fig.add_trace(go.Scatter(x=x, y=ind["mfi"], name="MFI", line=dict(color="#1F5C4A", width=1.3)), row=4, col=1)
    for lvl in (40, 60):
        fig.add_hline(y=lvl, line=dict(width=0.7, dash="dash", color=NEUTRAL), row=4, col=1)
    fig.update_layout(
        height=760,
        xaxis_rangeslider_visible=False,
        margin=dict(l=8, r=60, t=24, b=8),
        legend=dict(orientation="h", y=1.04),
        hovermode="x unified",
    )
    fig.update_xaxes(type="category", nticks=8)
    return fig


# Diverging scale for % change: red (down) -> neutral grey at 0 -> green (up), symmetric around zero.
DIVERGING = [[0.0, DOWN], [0.5, "#E9ECEA"], [1.0, UP]]


def _symmetric_range(values, floor: float = 1.0) -> float:
    vals = [abs(v) for v in values if v is not None]
    return max(max(vals, default=floor), floor)


def sector_treemap(sectors: list[dict], color_key: str = "avg_change_pct") -> go.Figure:
    """One tile per sector: area = turnover, colour = change %. Hover shows breadth and the top mover."""
    rows = [s for s in sectors if s["turnover_bdt"]]
    lim = _symmetric_range([s[color_key] for s in rows])
    fig = go.Figure(
        go.Treemap(
            labels=[s["sector"] for s in rows],
            parents=[""] * len(rows),
            values=[s["turnover_bdt"] for s in rows],
            marker=dict(
                colors=[s[color_key] or 0 for s in rows],
                colorscale=DIVERGING,
                cmin=-lim,
                cmax=lim,
                cmid=0,
                line=dict(width=2, color="white"),
                colorbar=dict(title="%", thickness=10),
            ),
            text=[f"{s[color_key]:+.2f}%" if s[color_key] is not None else "–" for s in rows],
            texttemplate="<b>%{label}</b><br>%{text}",
            root_color="rgba(0,0,0,0)",
            pathbar=dict(visible=False),
            customdata=[
                [s["advancers"], s["decliners"], s["turnover_share_pct"] or 0, s["top_gainer"] or "-", s["top_loser"] or "-"] for s in rows
            ],
            hovertemplate=(
                "<b>%{label}</b><br>Change: %{text}<br>Turnover: %{value:,.0f} BDT (%{customdata[2]:.1f}%)"
                "<br>Up %{customdata[0]} · Down %{customdata[1]}<br>Top gainer %{customdata[3]} · Top loser %{customdata[4]}<extra></extra>"
            ),
        )
    )
    fig.update_layout(height=520, margin=dict(l=4, r=4, t=4, b=4))
    return fig


def returns_heatmap(sectors: list[dict], periods: dict[str, str]) -> go.Figure:
    """Sectors x periods, colour = median return of the sector's shares over that period."""
    names = [s["sector"] for s in sectors]
    z = [[s.get(k) for k in periods] for s in sectors]
    lim = _symmetric_range([v for row in z for v in row], floor=5.0)
    fig = go.Figure(
        go.Heatmap(
            z=z,
            x=list(periods.values()),
            y=names,
            colorscale=DIVERGING,
            zmin=-lim,
            zmax=lim,
            zmid=0,
            xgap=2,
            ygap=2,
            text=[[f"{v:+.1f}%" if v is not None else "" for v in row] for row in z],
            texttemplate="%{text}",
            hovertemplate="<b>%{y}</b><br>%{x}: %{z:+.2f}% (median)<extra></extra>",
            colorbar=dict(title="%", thickness=10),
        )
    )
    fig.update_layout(height=max(320, 26 * len(names) + 80), margin=dict(l=4, r=4, t=8, b=8), yaxis=dict(autorange="reversed"))
    return fig


# ------------------------------------------------------------------------------------------- interactive chart page
OVERLAY_COLORS = ["#C98A1B", "#3B6EA5", "#8E5BB5", "#2F8F83", "#B5577A", "#6B6B6B"]
SIGNAL_MARKS = {"Buy": ("triangle-up", UP), "Sell": ("triangle-down", DOWN), "Watchlist": ("diamond", "#C98A1B")}


def _rangebreaks(dates: list[str]) -> list[dict]:
    """Hide the days the market was shut (weekends and holidays) so daily candles sit side by side on a date axis."""
    if len(dates) < 2:
        return []
    have = pd.to_datetime(pd.Series(dates))
    every = pd.date_range(have.iloc[0], have.iloc[-1], freq="D")
    missing = every.difference(pd.DatetimeIndex(have))
    traded_weekdays = set(have.dt.weekday)
    breaks = []
    if not traded_weekdays & {4, 5}:  # never a Friday or Saturday session: hide the DSE weekend by pattern
        breaks.append(dict(bounds=["fri", "sun"]))
        missing = missing[~missing.weekday.isin([4, 5])]
    if len(missing):
        breaks.append(dict(values=missing.strftime("%Y-%m-%d").tolist()))
    return breaks


def interactive_chart(d: dict, show: set[str], hlines: list[float] | None = None, trendline: dict | None = None) -> go.Figure:
    """Candles with optional overlays (sma*/ema*/bollinger, swings, fibonacci, signals, plan) and panels (volume, rsi, macd).
    `d` is the GET /api/v1/chart/{symbol} response; `show` holds the names of the layers to draw."""
    c, ov, pn = d["candles"], d["overlays"], d["panels"]
    x, n = c["datetime"], len(c["datetime"])
    panels = [p for p in ("volume", "rsi", "macd") if p in show]
    heights = [1.0] + [0.22] * len(panels)
    fig = make_subplots(
        rows=1 + len(panels),
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.02,
        row_heights=[h / sum(heights) for h in heights],
        subplot_titles=[""] + [{"volume": "Volume", "rsi": "RSI", "macd": "MACD"}[p] for p in panels],
    )
    fig.add_trace(
        go.Candlestick(
            x=x,
            open=c["open"],
            high=c["high"],
            low=c["low"],
            close=c["close"],
            name=d["symbol"],
            increasing_line_color=UP,
            decreasing_line_color=DOWN,
        ),
        row=1,
        col=1,
    )
    avgs = [k for k in ov if k.startswith(("sma", "ema")) and k[:3] in show]
    for i, key in enumerate(avgs):
        fig.add_trace(
            go.Scatter(x=x, y=ov[key], name=key.upper(), line=dict(width=1.3, color=OVERLAY_COLORS[i % len(OVERLAY_COLORS)])), row=1, col=1
        )
    if "bollinger" in show:
        bb = d["params"]["bollinger"]
        band = dict(width=0.9, color="#7A8AA8")
        fig.add_trace(go.Scatter(x=x, y=ov["bb_upper"], name=f"BB upper ({bb['period']}, {bb['std']})", line=band), row=1, col=1)
        fig.add_trace(
            go.Scatter(x=x, y=ov["bb_lower"], name="BB lower", line=band, fill="tonexty", fillcolor="rgba(122,138,168,0.08)"), row=1, col=1
        )
        fig.add_trace(go.Scatter(x=x, y=ov["bb_middle"], name="BB middle", line=dict(width=0.9, dash="dot", color="#7A8AA8")), row=1, col=1)

    if "swings" in show and d["swings"]:
        for kind, sym, color, label in (("swing_low", "triangle-up", UP, "Swing low"), ("swing_high", "triangle-down", DOWN, "Swing high")):
            pts = [s for s in d["swings"] if s["type"] == kind]
            fig.add_trace(
                go.Scatter(
                    x=[s["datetime"] for s in pts],
                    y=[s["price"] for s in pts],
                    mode="markers+text",
                    text=[s["classification"] or "" for s in pts],
                    textposition="bottom center" if kind == "swing_low" else "top center",
                    textfont=dict(size=9, color=color),
                    name=label,
                    marker=dict(symbol=sym, size=8, color=color, line=dict(width=0)),
                    hovertemplate=f"{label} %{{y:,.2f}} %{{text}}<extra></extra>",
                ),
                row=1,
                col=1,
            )

    eng = d.get("engine") or {}
    fib = eng.get("fibonacci")
    if "fibonacci" in show and fib:
        a = fib["anchor"]
        start = max(min(a["low_date"], a["high_date"]), x[0])
        leg = [a["low_date"], a["high_date"]] if a["direction"] == "up" else [a["high_date"], a["low_date"]]
        prices = [a["low"], a["high"]] if a["direction"] == "up" else [a["high"], a["low"]]
        if leg[0] >= x[0]:
            fig.add_trace(
                go.Scatter(x=leg, y=prices, mode="lines", name="Fibonacci leg", line=dict(width=1, dash="dash", color="#B08D2E")),
                row=1,
                col=1,
            )
        for lv in fib["levels"]:
            in_zone = fib["zone"] and fib["zone"]["ratio"] == lv["ratio"] and lv["kind"] == "retracement"
            fig.add_shape(
                type="line",
                x0=start,
                x1=x[-1],
                y0=lv["price"],
                y1=lv["price"],
                line=dict(width=1.6 if in_zone else 0.8, dash="dot", color="#B08D2E"),
                row=1,
                col=1,
            )
            fig.add_annotation(  # in the right margin, beside the price axis, so the labels never cover candles
                xref="paper",
                yref="y",
                x=1.0,
                y=lv["price"],
                text=f"{'ext' if lv['kind'] == 'extension' else 'fib'} {lv['ratio']}",
                showarrow=False,
                xanchor="left",
                xshift=48,
                font=dict(size=9, color="#8A6D1E"),
            )

    if "signals" in show and d["signals"]:
        idx = {dt: i for i, dt in enumerate(x)}
        for action, (sym, color) in SIGNAL_MARKS.items():
            pts = [s for s in d["signals"] if s["action"] == action and s["bar"] in idx]
            if not pts:
                continue
            below = action != "Sell"
            fig.add_trace(
                go.Scatter(
                    x=[s["bar"] for s in pts],
                    y=[c["low"][idx[s["bar"]]] * 0.97 if below else c["high"][idx[s["bar"]]] * 1.03 for s in pts],
                    mode="markers",
                    name=f"{action} signal",
                    marker=dict(symbol=sym, size=12, color=color, line=dict(width=1, color="white")),
                    customdata=[[s["datetime"], s["score"], s["confidence"] or 0] for s in pts],
                    hovertemplate=f"{action} on %{{customdata[0]}} · score %{{customdata[1]:.1f}} · conf %{{customdata[2]:.0f}}%<extra></extra>",
                ),
                row=1,
                col=1,
            )

    plan, sig = eng.get("plan"), eng.get("signal")
    if "plan" in show and plan and sig:
        x0 = x[max(0, n - max(5, n // 6))]  # the last sixth of the visible bars
        lines = [("Entry", plan["entry"], NEUTRAL, "dash"), ("Stop", plan["stop_loss"], DOWN, "solid")]
        lines += [(f"Target {i}", t, UP, "solid") for i, t in enumerate(plan["targets"], 1)]
        for label, y, color, dash in lines:
            if y is None:
                continue
            fig.add_shape(type="line", x0=x0, x1=x[-1], y0=y, y1=y, line=dict(width=1.5, color=color, dash=dash), row=1, col=1)
            fig.add_annotation(
                x=x0, y=y, text=f"{label} {y:,.2f}", showarrow=False, xanchor="right", font=dict(size=10, color=color), row=1, col=1
            )
        fig.add_annotation(
            x=x[-1],
            y=c["high"][-1],
            text=f"<b>{sig['action']}</b> · score {sig['score']:.0f}",
            showarrow=True,
            arrowhead=2,
            ay=-36,
            font=dict(size=11),
            bgcolor="rgba(255,255,255,0.85)",
            row=1,
            col=1,
        )

    for y in hlines or []:
        fig.add_hline(y=y, line=dict(width=1.2, color="#2563EB"), annotation_text=f"{y:,.2f}", annotation_position="top left", row=1, col=1)
    if trendline:
        # Snap both ends to a bar: a date the market was shut sits inside a hidden range break and would not be drawn.
        snap = lambda day: x[min(max(bisect.bisect_left(x, day), 0), n - 1)]  # noqa: E731
        fig.add_trace(
            go.Scatter(
                x=[snap(trendline["x0"]), snap(trendline["x1"])],
                y=[trendline["y0"], trendline["y1"]],
                mode="lines",
                name="Trendline",
                line=dict(width=1.6, color="#2563EB"),
            ),
            row=1,
            col=1,
        )

    row = 2
    if "volume" in show:
        colors = [UP if (cl or 0) >= (op or 0) else DOWN for op, cl in zip(c["open"], c["close"])]
        fig.add_trace(go.Bar(x=x, y=c["volume"], name="Volume", marker_color=colors, opacity=0.6), row=row, col=1)
        fig.add_trace(
            go.Scatter(x=x, y=pn["volume_ma"], name=f"Vol MA{d['params']['volume_ma']}", line=dict(width=1.1, color="#3B6EA5")),
            row=row,
            col=1,
        )
        row += 1
    if "rsi" in show:
        r = d["params"]["rsi"]
        fig.add_trace(go.Scatter(x=x, y=pn["rsi"], name=f"RSI {r['period']}", line=dict(color="#6B4FA0", width=1.3)), row=row, col=1)
        for lvl in (r["oversold"], r["overbought"]):
            fig.add_hline(y=lvl, line=dict(width=0.7, dash="dash", color=NEUTRAL), row=row, col=1)
        fig.update_yaxes(range=[0, 100], row=row, col=1)
        row += 1
    if "macd" in show:
        hist_colors = [UP if (h or 0) >= 0 else DOWN for h in pn["macd_hist"]]
        fig.add_trace(go.Bar(x=x, y=pn["macd_hist"], name="MACD hist", marker_color=hist_colors, opacity=0.6), row=row, col=1)
        fig.add_trace(go.Scatter(x=x, y=pn["macd"], name="MACD", line=dict(width=1.2, color="#3B6EA5")), row=row, col=1)
        fig.add_trace(go.Scatter(x=x, y=pn["macd_signal"], name="Signal line", line=dict(width=1.2, color="#C98A1B")), row=row, col=1)

    spikes = dict(showspikes=True, spikemode="across", spikesnap="cursor", spikethickness=1, spikedash="dot", spikecolor="#888")
    fig.update_xaxes(**spikes, rangebreaks=_rangebreaks(x) if d["timeframe"] == "D" else [])
    fig.update_yaxes(**spikes, side="right")
    fig.update_xaxes(rangeslider_visible=False)
    if d["timeframe"] == "D":
        fig.update_xaxes(
            rangeselector=dict(
                buttons=[
                    dict(count=1, label="1M", step="month", stepmode="backward"),
                    dict(count=3, label="3M", step="month", stepmode="backward"),
                    dict(count=6, label="6M", step="month", stepmode="backward"),
                    dict(count=1, label="YTD", step="year", stepmode="todate"),
                    dict(count=1, label="1Y", step="year", stepmode="backward"),
                    dict(step="all", label="All"),
                ],
                y=1.02,
                x=0,
            ),
            row=1,
            col=1,
        )
    fig.update_layout(
        height=520 + 170 * len(panels),
        margin=dict(l=8, r=100 if "fibonacci" in show and fib else 8, t=40, b=8),
        legend=dict(orientation="h", y=-0.04, yanchor="top"),
        hovermode="x unified",
        dragmode="pan",
        newshape=dict(line=dict(color="#2563EB", width=2)),
        uirevision=f"{d['symbol']}-{d['timeframe']}-{d['bars']}",  # keep zoom while toggling layers
    )
    return fig


# ------------------------------------------------------------------------------------------- news and financials page
SENTIMENT_COLORS = {"positive": UP, "negative": DOWN, "neutral": "#6B7A99"}
EVENT_MARKS = {
    "earnings": "star",
    "dividend": "diamond",
    "corporate_action": "square",
    "agm": "circle",
    "board_meeting": "circle-open",
    "rating": "hexagon",
    "price_sensitive": "triangle-up",
    "notice": "x",
}


def add_event_markers(fig: go.Figure, d: dict, events: list[dict], labels: dict[str, str]) -> go.Figure:
    """Mark each announcement above the candle of its day 0 (first session that could react), shaped by type and
    coloured by the keyword sentiment. `d` is the chart response the figure was drawn from."""
    c = d["candles"]
    x = c["datetime"]
    if not x:
        return fig
    for etype, shape in EVENT_MARKS.items():
        pts = []
        for e in events:
            if e["event_type"] != etype:
                continue
            day = e.get("day0") or e["published_date"]
            i = bisect.bisect_left(x, day)
            if i >= len(x) or day < x[0]:
                continue
            pts.append((x[i], c["high"][i] * 1.03, e))
        if not pts:
            continue
        fig.add_trace(
            go.Scatter(
                x=[p[0] for p in pts],
                y=[p[1] for p in pts],
                mode="markers",
                name=labels.get(etype, etype),
                marker=dict(
                    symbol=shape,
                    size=11,
                    color=[SENTIMENT_COLORS.get(p[2].get("sentiment_label"), NEUTRAL) for p in pts],
                    line=dict(width=1, color="white"),
                ),
                customdata=[
                    [p[2]["published_date"], p[2]["title"][:90], p[2].get("sentiment_label") or "", p[2].get("car_5")] for p in pts
                ],
                hovertemplate="%{customdata[0]} · %{customdata[1]}<br>sentiment: %{customdata[2]} · 5-day abnormal: %{customdata[3]}%<extra></extra>",
            ),
            row=1,
            col=1,
        )
    return fig


def event_study_bars(summary: list[dict], horizons: list[int]) -> go.Figure:
    """Mean cumulative abnormal return per group (bars) for each horizon."""
    fig = go.Figure()
    for i, h in enumerate(horizons):
        fig.add_trace(
            go.Bar(
                x=[g["label"] for g in summary],
                y=[g["horizons"][str(h)]["mean_car"] for g in summary],
                name=f"{h} day{'s' if h > 1 else ''}",
                marker_color=OVERLAY_COLORS[i % len(OVERLAY_COLORS)],
                customdata=[[g["horizons"][str(h)]["n"], g["horizons"][str(h)]["pct_positive"]] for g in summary],
                hovertemplate="%{x}: %{y:.2f}% (n=%{customdata[0]}, %{customdata[1]}% positive)<extra></extra>",
            )
        )
    fig.add_hline(y=0, line=dict(width=1, color=NEUTRAL))
    fig.update_layout(
        barmode="group",
        height=360,
        margin=dict(l=8, r=8, t=24, b=8),
        yaxis_title="Mean abnormal return, %",
        legend=dict(orientation="h", y=1.12),
    )
    return fig


def fundamentals_chart(annual: list[dict]) -> go.Figure:
    """EPS (bars) and NAV per share against the year-end share price."""
    years = [str(r["year"]) for r in annual]
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    fig.add_trace(go.Bar(x=years, y=[r["eps"] for r in annual], name="EPS (Tk)", marker_color="#3B6EA5", opacity=0.75), secondary_y=False)
    fig.add_trace(
        go.Scatter(x=years, y=[r["nav"] for r in annual], name="NAV per share (Tk)", line=dict(color="#C98A1B")), secondary_y=True
    )
    fig.add_trace(
        go.Scatter(
            x=years,
            y=[r["price_fy_end"] for r in annual],
            name="Share price at year end",
            line=dict(color=UP, dash="dot"),
            mode="lines+markers",
        ),
        secondary_y=True,
    )
    fig.update_yaxes(title_text="EPS", secondary_y=False)
    fig.update_yaxes(title_text="NAV / price", secondary_y=True)
    fig.update_layout(height=360, margin=dict(l=8, r=8, t=24, b=8), legend=dict(orientation="h", y=1.12))
    return fig
