"""Small layout pieces shared by the dashboard's panels (see static/dashboard.js)."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from trame.widgets import html

STATIC = Path(__file__).parent / "static"


def enable_static(server: Any) -> None:
    """Serve and load dashboard.js / dashboard.css (splitters, hints, pan/zoom)."""
    server.enable_module({"serve": {"__bms": str(STATIC)}, "scripts": ["__bms/dashboard.js"], "styles": ["__bms/dashboard.css"]})


@contextmanager
def hinted(classes: str = "", style: str = "", **kwargs: Any) -> Generator[None]:
    """A horizontally scrolling box that shows a shaded edge with a chevron on each side
    that has content cut off (click it to scroll). `kwargs` go to the outer box (e.g.
    v_if); `classes` and `style` to the scrolling box."""
    with html.Div(classes="bms-hint", style="height: 100%", **kwargs):
        html.Div("‹", classes="bms-edge bms-edge-left", title="More to the left")
        html.Div("›", classes="bms-edge bms-edge-right", title="More to the right")
        with html.Div(classes=f"bms-scroll {classes}", style=f"height: 100%; overflow-y: auto; {style}"):
            yield
