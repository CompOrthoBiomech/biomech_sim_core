"""The 3-D result panel (ADR-0013, ADR-0014): controls plus a server-rendered VTK view
of one FEBio result, for placing into a trame layout.

    panel = ResultPanel(server)
    with <drawer or column>:
        panel.controls()
    with <content>:
        panel.view()
    panel.load(entry)  # a ResultEntry, or None to clear

Its trame state names start with `prefix` ("rv_" by default), so it can sit next to
other panels. What is shown follows the variable: solid (node, element) variables show
the domains, surface variables the surfaces, and each keeps its own selection.
"""

from __future__ import annotations

from typing import Any

import vtk
from trame.widgets import html
from trame.widgets import vtk as vtk_widgets
from trame.widgets import vuetify3 as v3

from ..io.febio_result import Variable
from .pipeline import Display, ResultView
from .results import ResultEntry

SUM = "(sum over interfaces)"


class ResultPanel:
    def __init__(self, server: Any, prefix: str = "rv_") -> None:
        self.server, self.p = server, prefix
        self.state, self.ctrl = server.state, server.controller
        self.renderer = vtk.vtkRenderer()
        self.renderer.SetBackground(1.0, 1.0, 1.0)
        self.render_window = vtk.vtkRenderWindow()
        self.render_window.AddRenderer(self.renderer)
        self.render_window.OffScreenRenderingOn()
        interactor = vtk.vtkRenderWindowInteractor()
        interactor.SetRenderWindow(self.render_window)
        interactor.SetInteractorStyle(vtk.vtkInteractorStyleTrackballCamera())
        self.result_view = ResultView(self.renderer)
        self.display = Display()
        self.entry: ResultEntry | None = None
        self._view: Any = None
        # What is shown for solid (node/element) and for surface variables, kept apart so
        # switching variable type and back restores the user's choice.
        self._kind = "solid"
        self._shown: dict[str, tuple[list[str], list[str]]] = {}
        self._set(
            loaded=False,
            label="",
            variables=[],
            variable=None,
            measures=[],
            measure=None,
            copies=[],
            copy=SUM,
            domains=[],
            visible_domains=[],
            surfaces=[],
            visible_surfaces=[],
            n_states=1,
            time_index=0,
            time_label="",
            deformed=True,
            robust_range=True,
            smooth=False,
            can_smooth=False,
            range_label="",
        )
        self.state.change(self.k("variable"))(lambda **_: self.on_variable())
        names = ("measure", "copy", "visible_domains", "visible_surfaces", "time_index", "deformed", "robust_range", "smooth")
        self.state.change(*map(self.k, names))(lambda **_: self.on_display())

    # -- state helpers ----------------------------------------------------------------
    def k(self, name: str) -> str:
        """The trame state name of a panel variable."""
        return self.p + name

    def get(self, name: str) -> Any:
        return self.state[self.k(name)]

    def _set(self, **values: Any) -> None:
        self.state.update({self.k(n): v for n, v in values.items()})

    # -- loading and state changes ----------------------------------------------------
    def load(self, entry: ResultEntry | None) -> None:
        """Show a result (None: show nothing and release the file)."""
        if entry is None:
            self.result_view.close()
            self.entry = None
            self._set(loaded=False, label="", variables=[], variable=None, domains=[], surfaces=[], range_label="")
            self.result_view.scalar_bar.VisibilityOff()
            self._render()
            return
        self.result_view.load(entry)
        self.entry = entry
        result = self.result_view.result
        assert result is not None
        d = self.display = self.result_view.default_display()
        self._kind, self._shown = "solid", {}
        variables = self.result_view.variables()
        self._set(
            loaded=True,
            label=entry.label + ("" if entry.converged else " (did not converge)"),
            domains=sorted(result.domains),
            surfaces=sorted(result.surfaces),
            visible_domains=sorted(d.domains),
            visible_surfaces=sorted(d.surfaces),
            variables=[{"title": f"{v.name} ({v.location})", "value": key} for key, v in variables.items()],
            n_states=result.n_states,
            time_index=result.n_states - 1,
            variable="element:stress" if "element:stress" in variables else None,
        )
        self.on_variable()
        self.reset_camera("anterior")

    def on_variable(self) -> None:
        variable = self.get("variable")
        v = self.result_view.variables().get(variable or "") if self.result_view.result else None
        measures = list(v.measures) if v else []
        self._set(
            measures=measures,
            measure=("effective" if "effective" in measures else measures[0]) if measures else None,
            copies=[SUM if c == "" else c for c in self.result_view.copies(variable)],
            copy=SUM,
            can_smooth=v is not None and v.location != "node",
        )
        kind = "surface" if v is not None and v.location == "surface" else "solid"
        if kind != self._kind:
            self._shown[self._kind] = (list(self.get("visible_domains") or []), list(self.get("visible_surfaces") or []))
            domains, surfaces = self._shown.get(kind) or self._default_shown(kind, v)
            self._set(visible_domains=domains, visible_surfaces=surfaces)
            self._kind = kind
        self.on_display()

    def _default_shown(self, kind: str, v: Variable | None) -> tuple[list[str], list[str]]:
        """Solid variables: the soft tissue. Surface variables: the surfaces carrying
        the variable, only those with nonzero data if any (e.g. in contact)."""
        result = self.result_view.result
        if kind == "solid" or v is None or result is None:
            return (sorted(self.result_view.default_display().domains) if result else []), []
        data = result.surface_data(int(self.get("time_index") or 0), v.name, self.get("measure") or "value")
        nonzero = sorted(name for name, values in data.items() if values[""].any())
        return [], nonzero or sorted(data)

    def on_display(self) -> None:
        result = self.result_view.result
        if result is None:
            return
        d = self.display
        d.variable, d.measure = self.get("variable"), self.get("measure") or "value"
        d.copy = "" if self.get("copy") in (None, SUM) else self.get("copy")
        d.domains, d.surfaces = set(self.get("visible_domains") or []), set(self.get("visible_surfaces") or [])
        d.state, d.deformed = int(self.get("time_index") or 0), bool(self.get("deformed"))
        d.robust_range, d.smooth = bool(self.get("robust_range")), bool(self.get("smooth") and self.get("can_smooth"))
        self.result_view.update(d)
        r = self.result_view.range
        self._set(
            time_label=f"t = {self.result_view.time(d.state):g} (state {d.state % result.n_states + 1} of {result.n_states})",
            range_label="" if r is None else f"range {r[0]:.4g} … {r[1]:.4g}",
        )
        self._render()

    def reset_camera(self, view: str = "anterior") -> None:
        self.result_view.reset_camera(view)
        self._render()

    def _render(self) -> None:
        if self._view is not None:
            self._view.update()

    # -- UI pieces ----------------------------------------------------------------------
    def controls(self) -> None:
        """The panel's controls, in the current layout context."""
        k = self.k
        with html.Div(v_show=(k("loaded"),)):
            html.Div(f"{{{{ {k('label')} }}}}", classes="text-subtitle-2")
            html.Div(f"{{{{ {k('time_label')} }}}}", classes="text-caption mb-2")
            with html.Div(classes="d-flex mb-2"):
                v3.VBtn("Anterior", click=lambda: self.reset_camera("anterior"), variant="tonal", size="small", classes="mr-1")
                v3.VBtn("Superior", click=lambda: self.reset_camera("superior"), variant="tonal", size="small", classes="mr-1")
                v3.VBtn(icon="mdi-crop-free", click=lambda: self.reset_camera("keep"), variant="tonal", size="small")
            v3.VSelect(label="Variable", v_model=(k("variable"),), items=(k("variables"),), density="compact")
            v3.VSelect(label="Measure", v_model=(k("measure"),), items=(k("measures"),), density="compact", v_show=f"{k('measures')}.length > 1")
            v3.VSelect(label="Interface", v_model=(k("copy"),), items=(k("copies"),), density="compact", v_show=f"{k('copies')}.length > 0")
            v3.VSlider(label="State", v_model=(k("time_index"),), min=0, max=(f"{k('n_states')} - 1",), step=1, density="compact", hide_details=True)
            v3.VSwitch(label="Deformed", v_model=(k("deformed"),), density="compact", hide_details=True)
            v3.VSwitch(
                label="Smooth (average to nodes)",
                v_model=(k("smooth"),),
                disabled=(f"!{k('can_smooth')}",),
                density="compact",
                hide_details=True,
            )
            v3.VSwitch(label="Robust range (1st-99th pct)", v_model=(k("robust_range"),), density="compact", hide_details=True)
            html.Div(f"{{{{ {k('range_label')} }}}}", classes="text-caption mb-3")
            for label, value, items in (("Domains", "visible_domains", "domains"), ("Surfaces", "visible_surfaces", "surfaces")):
                v3.VSelect(
                    label=label,
                    v_model=(k(value),),
                    items=(k(items),),
                    multiple=True,
                    chips=True,
                    closable_chips=True,
                    density="compact",
                )

    def view(self) -> None:
        """The 3-D view, in the current layout context."""
        self._view = vtk_widgets.VtkRemoteView(self.render_window, interactive_ratio=1)
