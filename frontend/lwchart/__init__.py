"""A small Streamlit component around TradingView Lightweight Charts (Apache-2.0, vendored in ./frontend).

The browser loads the library from this folder, not from a CDN, so charts work offline and inside the Docker image.
Specs come from tv_charts.py; render() draws one and returns nothing."""

from pathlib import Path

import streamlit.components.v1 as components

_component = components.declare_component("lightweight_chart", path=str(Path(__file__).parent / "frontend"))


def render(spec: dict, key: str | None = None, filename: str = "chart") -> None:
    """Draw a chart spec. Give a stable `key` so zoom and pan survive reruns of the page."""
    _component(spec=spec, filename=filename, key=key, default=None)
