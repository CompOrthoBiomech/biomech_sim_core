"""3-D viewer of one study's FEBio results: a result list around the `ResultPanel`.

    biomech-sim-viewer <study root> [--server --port 8080]

Lists every HDF5 result referenced by the study's handles (e.g. each mesh-convergence
level) and shows one at a time. For browsing many studies, use `biomech-sim-dashboard`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from trame.app import get_server
from trame.ui.vuetify3 import SinglePageWithDrawerLayout
from trame.widgets import html
from trame.widgets import vuetify3 as v3

from .result_panel import ResultPanel
from .results import ResultEntry, find_results


class Viewer:
    def __init__(self, study_root: Path, server: Any = None) -> None:
        self.server = server or make_server()
        self.state = self.server.state
        self.entries: dict[str, ResultEntry] = {e.label: e for e in find_results(study_root)}
        self.panel = ResultPanel(self.server)
        s = self.state
        s.study = str(study_root)
        s.results = list(self.entries)
        s.result = None
        s.change("result")(self.on_result)
        self._build_ui()
        if s.results:
            s.result = s.results[0]
            self.on_result(s.result)

    def on_result(self, result: str | None = None, **_: Any) -> None:
        self.panel.load(self.entries.get(result or ""))

    def _build_ui(self) -> None:
        with SinglePageWithDrawerLayout(self.server) as layout:
            layout.title.set_text("biomech_sim results")
            with layout.drawer as drawer:
                drawer.width = 360
                with v3.VContainer(classes="pa-3"):
                    html.Div("{{ study }}", classes="text-caption mb-2")
                    v3.VSelect(label="Result", v_model=("result",), items=("results",), density="compact")
                    self.panel.controls()
            with layout.content, v3.VContainer(fluid=True, classes="pa-0 fill-height"):
                self.panel.view()


def make_server(name: str | None = None) -> Any:
    server = get_server(name, client_type="vue3")
    assert server is not None
    return server


def main() -> None:
    server = make_server()
    server.cli.add_argument("study", nargs="?", default=".", help="study root (has config/config.yaml and handles/)")
    args, _ = server.cli.parse_known_args()
    Viewer(Path(args.study).resolve(), server)
    server.start()


if __name__ == "__main__":
    main()
