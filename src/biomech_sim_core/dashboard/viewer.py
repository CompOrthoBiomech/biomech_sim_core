"""3-D viewer of a study's FEBio results (trame; rendered on the server).

    biomech-sim-viewer <study root> [--port 8080]

Lists every HDF5 result referenced by the study's handles (e.g. each mesh-convergence
level), and shows one at a time: domains and surfaces to show, a plot variable and
measure (e.g. stress / effective, contact pressure summed over each surface's
interfaces or one interface's copy), the time state, and the deformed shape. Data are
read from the HDF5 blob in place, only what is shown.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import vtk
from trame.app import get_server
from trame.ui.vuetify3 import SinglePageWithDrawerLayout
from trame.widgets import html
from trame.widgets import vtk as vtk_widgets
from trame.widgets import vuetify3 as v3

from ..io.febio_result import Variable
from .pipeline import Display, ResultView
from .results import ResultEntry, find_results

_SUM = "(sum over interfaces)"


class Viewer:
    def __init__(self, study_root: Path, server: Any = None) -> None:
        self.server = server or _server()
        self.state, self.ctrl = self.server.state, self.server.controller
        self.entries: dict[str, ResultEntry] = {e.label: e for e in find_results(study_root)}
        self.renderer = vtk.vtkRenderer()
        self.renderer.SetBackground(1.0, 1.0, 1.0)
        self.render_window = vtk.vtkRenderWindow()
        self.render_window.AddRenderer(self.renderer)
        self.render_window.OffScreenRenderingOn()
        interactor = vtk.vtkRenderWindowInteractor()
        interactor.SetRenderWindow(self.render_window)
        interactor.SetInteractorStyle(vtk.vtkInteractorStyleTrackballCamera())
        self.view = ResultView(self.renderer)
        self.display = Display()
        # What is shown for solid (node/element) and for surface variables, kept apart so
        # switching variable type and back restores the user's choice.
        self._kind = "solid"
        self._shown: dict[str, tuple[list[str], list[str]]] = {}

        s = self.state
        s.study = str(study_root)
        s.results = list(self.entries)
        s.result = None
        s.variables, s.variable = [], None
        s.measures, s.measure = [], None
        s.copies, s.copy = [], _SUM
        s.domains, s.visible_domains = [], []
        s.surfaces, s.visible_surfaces = [], []
        s.n_states, s.time_index, s.time_label = 1, 0, ""
        s.deformed, s.robust_range, s.smooth, s.can_smooth = True, True, False, False
        s.range_label = ""
        s.change("result")(self.on_result)
        s.change("variable")(self.on_variable)
        s.change("measure", "copy", "visible_domains", "visible_surfaces", "time_index", "deformed", "robust_range", "smooth")(self.on_display)
        self._build_ui()
        if s.results:
            s.result = s.results[0]
            self.on_result(s.result)

    # -- state changes -------------------------------------------------------------
    def on_result(self, result: str | None = None, **_: Any) -> None:
        if not result or result not in self.entries:
            return
        self.view.load(self.entries[result])
        d = self.display = self.view.default_display()
        assert self.view.result is not None
        s = self.state
        s.domains, s.surfaces = sorted(self.view.result.domains), sorted(self.view.result.surfaces)
        s.visible_domains, s.visible_surfaces = sorted(d.domains), sorted(d.surfaces)
        self._kind, self._shown = "solid", {}
        s.variables = [{"title": f"{v.name} ({v.location})", "value": key} for key, v in self.view.variables().items()]
        s.n_states = self.view.result.n_states
        s.time_index = self.view.result.n_states - 1
        prefer = "element:stress"
        s.variable = prefer if prefer in self.view.variables() else None
        self.on_variable(s.variable)
        self.ctrl.view_reset_camera()

    def on_variable(self, variable: str | None = None, **_: Any) -> None:
        s = self.state
        v = self.view.variables().get(variable or "")
        s.measures = list(v.measures) if v else []
        s.measure = ("effective" if "effective" in s.measures else s.measures[0]) if s.measures else None
        s.copies = [_SUM if c == "" else c for c in self.view.copies(variable)]
        s.copy = _SUM
        s.can_smooth = v is not None and v.location != "node"
        kind = "surface" if v is not None and v.location == "surface" else "solid"
        if kind != self._kind:
            self._shown[self._kind] = (list(s.visible_domains or []), list(s.visible_surfaces or []))
            s.visible_domains, s.visible_surfaces = self._shown.get(kind) or self._default_shown(kind, v)
            self._kind = kind
        self.on_display()

    def _default_shown(self, kind: str, v: Variable | None) -> tuple[list[str], list[str]]:
        """Solid variables: the soft tissue. Surface variables: the surfaces carrying
        the variable, only those with nonzero data if any (e.g. in contact)."""
        if kind == "solid" or v is None or self.view.result is None:
            return sorted(self.view.default_display().domains), []
        data = self.view.result.surface_data(int(self.state.time_index or 0), v.name, self.state.measure or "value")
        nonzero = sorted(name for name, values in data.items() if values[""].any())
        return [], nonzero or sorted(data)

    def on_display(self, **_: Any) -> None:
        s, d = self.state, self.display
        d.variable, d.measure = s.variable, s.measure or "value"
        d.copy = "" if s.copy in (None, _SUM) else s.copy
        d.domains, d.surfaces = set(s.visible_domains or []), set(s.visible_surfaces or [])
        d.state, d.deformed, d.robust_range = int(s.time_index or 0), bool(s.deformed), bool(s.robust_range)
        d.smooth = bool(s.smooth and s.can_smooth)
        self.view.update(d)
        if self.view.result is not None:
            s.time_label = f"t = {self.view.time(d.state):g} (state {d.state % self.view.result.n_states + 1} of {self.view.result.n_states})"
        s.range_label = "" if self.view.range is None else f"range {self.view.range[0]:.4g} … {self.view.range[1]:.4g}"
        self.ctrl.view_update()

    def reset_camera(self, view: str = "anterior") -> None:
        self.view.reset_camera(view)
        self.ctrl.view_update()

    # -- layout --------------------------------------------------------------------
    def _build_ui(self) -> None:
        with SinglePageWithDrawerLayout(self.server) as layout:
            layout.title.set_text("biomech_sim results")
            with layout.toolbar:
                v3.VSpacer()
                html.Div("{{ time_label }}", classes="mx-4 text-body-2")
                v3.VBtn("Anterior", click=lambda: self.reset_camera("anterior"), variant="text")
                v3.VBtn("Superior", click=lambda: self.reset_camera("superior"), variant="text")
                v3.VBtn(icon="mdi-crop-free", click=lambda: self.reset_camera("keep"))
            with layout.drawer as drawer:
                drawer.width = 360
                with v3.VContainer(classes="pa-3"):
                    html.Div("{{ study }}", classes="text-caption mb-2")
                    v3.VSelect(label="Result", v_model=("result",), items=("results",), density="compact")
                    v3.VSelect(label="Variable", v_model=("variable",), items=("variables",), density="compact")
                    v3.VSelect(label="Measure", v_model=("measure",), items=("measures",), density="compact", v_show="measures.length > 1")
                    v3.VSelect(label="Interface", v_model=("copy",), items=("copies",), density="compact", v_show="copies.length > 0")
                    v3.VSlider(label="State", v_model=("time_index",), min=0, max=("n_states - 1",), step=1, density="compact", hide_details=True)
                    v3.VSwitch(label="Deformed", v_model=("deformed",), density="compact", hide_details=True)
                    v3.VSwitch(
                        label="Smooth (average to nodes)", v_model=("smooth",), disabled=("!can_smooth",), density="compact", hide_details=True
                    )
                    v3.VSwitch(label="Robust range (1st-99th pct)", v_model=("robust_range",), density="compact", hide_details=True)
                    html.Div("{{ range_label }}", classes="text-caption mb-3")
                    v3.VSelect(
                        label="Domains",
                        v_model=("visible_domains",),
                        items=("domains",),
                        multiple=True,
                        chips=True,
                        closable_chips=True,
                        density="compact",
                    )
                    v3.VSelect(
                        label="Surfaces",
                        v_model=("visible_surfaces",),
                        items=("surfaces",),
                        multiple=True,
                        chips=True,
                        closable_chips=True,
                        density="compact",
                    )
            with layout.content, v3.VContainer(fluid=True, classes="pa-0 fill-height"):
                view = vtk_widgets.VtkRemoteView(self.render_window, interactive_ratio=1)
                self.ctrl.view_update = view.update
                self.ctrl.view_reset_camera = lambda: self.reset_camera("anterior")


def _server() -> Any:
    server = get_server(client_type="vue3")
    assert server is not None
    return server


def main() -> None:
    server = _server()
    server.cli.add_argument("study", nargs="?", default=".", help="study root (has config/config.yaml and handles/)")
    args, _ = server.cli.parse_known_args()
    Viewer(Path(args.study).resolve(), server)
    server.start()


if __name__ == "__main__":
    main()
