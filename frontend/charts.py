"""Plotly charts for the sector, news and fundamentals views. Price (candlestick) charts are in tv_charts.py,
drawn with TradingView Lightweight Charts."""

import plotly.graph_objects as go
from plotly.subplots import make_subplots

UP, DOWN, NEUTRAL = "#1F7A5C", "#B23A3A", "#7A8A83"
OVERLAY_COLORS = ["#C98A1B", "#3B6EA5", "#8E5BB5", "#2F8F83", "#B5577A", "#6B6B6B"]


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


# ------------------------------------------------------------------------------------------- news and financials page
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
