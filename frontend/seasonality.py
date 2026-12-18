"""Price Seasonality section: compare each calendar month's move across the last few years (used by the Chart and home pages)."""

import plotly.graph_objects as go
import streamlit as st
from api import call

# Fixed categorical order; the newest year always takes the first slot, so switching 3Y/4Y/5Y never repaints a year.
YEAR_COLORS = ("#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647")
RANGES = {3: "3Y", 4: "4Y", 5: "5Y"}
TEXT, MUTED, GRID = "#1B2420", "#666666", "#E6E9E8"


@st.cache_data(ttl=300, show_spinner=False)
def fetch(symbol: str, years: int, as_of):  # as_of (last stored date) busts the cache after a data refresh
    return call("GET", f"/api/v1/seasonality/{symbol}", params={"years": years}, timeout=60)


def _spread(values: list[float], gap: float) -> list[float]:
    """Push end labels apart vertically so close lines don't print on top of each other."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    out = list(values)
    for a, b in zip(order, order[1:]):
        if out[b] - out[a] < gap:
            out[b] = out[a] + gap
    return out


def seasonality_figure(d: dict) -> go.Figure:
    months = d["months"]
    years = sorted(d["years"], key=lambda y: y["year"], reverse=True)  # newest first: slot 1
    fig = go.Figure()
    ends = []
    for i, y in enumerate(years):
        color = YEAR_COLORS[i % len(YEAR_COLORS)]
        fig.add_trace(
            go.Scatter(
                x=months,
                y=y["cumulative_pct"],
                name=str(y["year"]),
                mode="lines+markers",
                line=dict(width=2, color=color),
                marker=dict(size=8, color=color, line=dict(width=2, color="#FFFFFF")),
                customdata=[[m] for m in y["monthly_pct"]],
                hovertemplate=f"<b>{y['year']}</b> %{{x}}<br>Since last year's close: %{{y:+.2f}}%"
                "<br>This month: %{customdata[0]:+.2f}%<extra></extra>",
            )
        )
        last = y["months_stored"] - 1
        ends.append((months[last], y["cumulative_pct"][last], str(y["year"]), color))

    values = [v for _, v, _, _ in ends]
    all_y = [v for y in years for v in y["cumulative_pct"] if v is not None]
    gap = max(1.0, (max(all_y) - min(all_y)) * 0.07) if all_y else 1.0
    placed = _spread(values, gap)
    for (x, v, label, color), yl in zip(ends, placed):
        fig.add_annotation(
            x=x,
            y=yl,
            text=f"<b>{label}</b>",
            showarrow=False,
            xanchor="left",
            xshift=10,
            font=dict(size=11, color=TEXT),
            bgcolor="#FFFFFF",
            bordercolor=color,
            borderwidth=2,
            borderpad=2,
        )
    fig.add_hline(y=0, line=dict(color="#B9C0BD", width=1))
    fig.update_layout(
        height=420,
        margin=dict(l=10, r=70, t=10, b=10),
        hovermode="closest",
        legend=dict(orientation="h", yanchor="top", y=-0.08, x=0, font=dict(color=MUTED)),
        plot_bgcolor="#FFFFFF",
        paper_bgcolor="#FFFFFF",
    )
    fig.update_xaxes(categoryorder="array", categoryarray=months, showgrid=True, gridcolor=GRID, tickfont=dict(color=MUTED))
    fig.update_yaxes(side="right", ticksuffix="%", tickformat=".0f", gridcolor=GRID, zeroline=False, tickfont=dict(color=MUTED))
    return fig


def render(symbol: str, as_of=None, key: str = "seasonality") -> None:
    """Draw the Price Seasonality card for `symbol`."""
    with st.container(border=True):
        head, pick = st.columns([4, 1])
        head.subheader("Price Seasonality")
        head.caption("Compare monthly movement across previous years: each line is the change since the previous year's last close.")
        years = pick.segmented_control("Years", list(RANGES), format_func=RANGES.get, default=5, key=f"{key}_years") or 5
        try:
            d = fetch(symbol, years, as_of)
        except Exception as exc:  # ApiError or transport failure
            st.error(str(exc))
            return
        if not d["years"]:
            st.info("Not enough history for seasonality yet.")
            return
        best = d["best_month"]
        m = st.columns(3)
        m[0].metric(
            "Best month",
            f"{best['name']} {best['avg_pct']:+.2f}%" if best else "–",
            help="Highest average month-on-month change over the years shown",
        )
        m[1].metric(
            "Consistency",
            f"{best['positive_years']}/{best['years']} years" if best else "–",
            help="Years in which the best month closed higher than the month before",
        )
        m[2].metric(
            "Years shown",
            d["years_shown"],
            help=f"{d['years_available']} calendar years stored" if d["years_shown"] < years else None,
        )
        st.plotly_chart(
            seasonality_figure(d),
            use_container_width=True,
            config={"displaylogo": False, "toImageButtonOptions": {"filename": f"{symbol}_seasonality", "scale": 2}},
            key=f"{key}_chart",
        )
        with st.expander("Monthly changes table"):
            st.dataframe(
                [
                    {"Year": str(y["year"]), **{mn: v for mn, v in zip(d["months"], y["monthly_pct"])}, "Year %": y["year_change_pct"]}
                    for y in sorted(d["years"], key=lambda y: y["year"], reverse=True)
                ]
                + [{"Year": "Average", **{s["name"]: s["avg_pct"] for s in d["month_stats"]}, "Year %": None}],
                hide_index=True,
                use_container_width=True,
            )
        st.caption(
            f"Back-adjusted daily closes up to {d['as_of']}, so bonus and rights issues are not counted as falls. "
            "Past seasonality does not predict future moves."
        )
