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
