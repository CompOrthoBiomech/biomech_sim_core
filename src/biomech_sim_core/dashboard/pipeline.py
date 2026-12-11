"""The viewer's VTK pipeline, independent of the web UI: one actor per domain and per
surface of a `FebioScene`, coloured by one measure of one plot variable."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import vtk

from ..fields import is_derived, tensor_kind
from ..io.febio_result import FebioResult, FebioScene, Variable
from ..models import UnitSystem
from .results import ResultEntry
from .shading import smooth_surface

#: Grey for blocks without the shown field; bones lighter than soft tissue.
_NO_DATA = (0.75, 0.75, 0.75)
_RIGID = (0.93, 0.91, 0.85)


@dataclass
class Display:
    """What is shown; the UI edits it and calls `ResultView.update`."""

    state: int = -1
    deformed: bool = True
    variable: str | None = None  # "<location>:<name>", see ResultView.variables
    measure: str = "value"
    copy: str = ""  # surface variables: one interface's copy ("" = the sum)
    domains: set[str] = field(default_factory=set)
    surfaces: set[str] = field(default_factory=set)
    smooth: bool = False  # element/surface data averaged to the nodes (per block)
    baseline: int | None = None  # show the change since this state (as the QoIs' baseline_time)
    robust_range: bool = True  # 1st-99th percentile (peaks at contact edges, horns) instead of min-max
    #: Robust range: leave out |values| below this before the percentiles (unloaded
    #: regions would otherwise pull the range towards zero and saturate the loaded
    #: region). None: 1% of the largest |value| shown. A QoI's own threshold when
    #: opened from the convergence table.
    near_zero: float | None = None
    fixed_range: tuple[float, float] | None = None


class ResultView:
    """Actors for one result in a renderer. Call `load` for a result, then `update`."""

    def __init__(self, renderer: vtk.vtkRenderer) -> None:
        self.renderer = renderer
        self.result: FebioResult | None = None
        self.scene: FebioScene | None = None
        self.units = UnitSystem()
        self.actors: dict[str, vtk.vtkActor] = {}  # "domain:<name>" / "surface:<name>"
        self.lut = vtk.vtkLookupTable()
        self.lut.SetHueRange(0.667, 0.0)  # blue (low) -> red (high)
        self.lut.Build()
        self.scalar_bar = vtk.vtkScalarBarActor()
        self.scalar_bar.SetLookupTable(self.lut)
        self.scalar_bar.SetNumberOfLabels(5)
        self.scalar_bar.SetWidth(0.08)
        self.scalar_bar.SetHeight(0.5)
        self.scalar_bar.SetPosition(0.84, 0.2)
        self.scalar_bar.UnconstrainedFontSizeOn()
        self.scalar_bar.SetVerticalTitleSeparation(8)
        for prop, size in ((self.scalar_bar.GetTitleTextProperty(), 16), (self.scalar_bar.GetLabelTextProperty(), 14)):
            prop.SetFontSize(size)
            prop.SetColor(0.1, 0.1, 0.1)
            prop.ShadowOff()
            prop.ItalicOff()
            prop.BoldOff()
        self.scalar_bar.VisibilityOff()
        renderer.AddViewProp(self.scalar_bar)
        self.range: tuple[float, float] | None = None
        self._shown: dict[str, np.ndarray] = {}  # visible block -> shown values

    def load(self, entry: ResultEntry) -> None:
        self.close()
        self.result = FebioResult(entry.open())
        self.scene = FebioScene(self.result)
        self.units = entry.units
        for name, grid in self.scene.domains.items():
            _, normals = smooth_surface(grid)
            mapper = vtk.vtkPolyDataMapper()
            mapper.SetInputConnection(normals.GetOutputPort())
            # Surfaces lie on the domains' boundaries: push the domains back so a shown
            # surface wins the depth test.
            mapper.SetRelativeCoincidentTopologyPolygonOffsetParameters(1.0, 1.0)
            self._add(f"domain:{name}", mapper, self.result.domains[name].rigid_or_shell)
        for name, poly in self.scene.surfaces.items():
            _, normals = smooth_surface(poly)
            mapper = vtk.vtkPolyDataMapper()
            mapper.SetInputConnection(normals.GetOutputPort())
            self._add(f"surface:{name}", mapper, False)

    def _add(self, key: str, mapper: vtk.vtkMapper, rigid: bool) -> None:
        mapper.SetLookupTable(self.lut)
        mapper.UseLookupTableScalarRangeOn()
        mapper.InterpolateScalarsBeforeMappingOn()  # smoothed fields: interpolate values, not colours
        mapper.SelectColorArray(FebioScene.ARRAY)
        actor = vtk.vtkActor()
        actor.SetMapper(mapper)
        actor.GetProperty().SetColor(*(_RIGID if rigid else _NO_DATA))
        self.renderer.AddActor(actor)
        self.actors[key] = actor

    def close(self) -> None:
        for actor in self.actors.values():
            self.renderer.RemoveActor(actor)
        self.actors.clear()
        if self.result is not None:
            self.result.close()
        self.result = self.scene = None

    def default_display(self) -> Display:
        """Soft tissue shown (multi-element domains that are not shells), no surfaces."""
        assert self.result is not None
        domains = {n for n, d in self.result.domains.items() if len(d.connectivity) > 1 and not d.rigid_or_shell}
        return Display(state=self.result.n_states - 1, domains=domains)

    def variables(self) -> dict[str, Variable]:
        """ "<location>:<name>" -> variable, for the last state."""
        assert self.result is not None
        return {f"{v.location}:{v.name}": v for v in self.result.variables()}

    def copies(self, variable: str | None) -> list[str]:
        """Interfaces with their own copy of a surface variable ("" = the sum)."""
        if self.result is None or not variable or not variable.startswith("surface:") or is_derived(variable.split(":", 1)[1]):
            return []
        others = {other for s in self.result.surfaces.values() for other in s.copies.values() if other}
        return ["", *sorted(others)]

    def unit(self, variable: Variable) -> str:
        if variable.name == "displacement":
            return self.units.length
        kind = tensor_kind(variable.name)
        return self.units.pressure if kind == "stress" else "-" if kind == "strain" else ""

    def update(self, d: Display) -> None:
        if self.result is None or self.scene is None:
            return
        state = d.state % self.result.n_states
        self.scene.set_state(state, d.deformed)
        variable = self.variables().get(d.variable or "")
        baseline = None if d.baseline is None else d.baseline % self.result.n_states
        values = self.scene.color_by(state, variable, d.measure, d.copy, d.smooth, baseline)
        shown: list[np.ndarray] = []
        for key, actor in self.actors.items():
            kind, name = key.split(":", 1)
            visible = name in (d.domains if kind == "domain" else d.surfaces)
            actor.SetVisibility(visible)
            mapper = actor.GetMapper()
            # The scene's own dataset, not the mapper's input: that is the shading filter's
            # output, which still has the previous arrays until it re-runs at render time.
            source = self.scene.domains[name] if kind == "domain" else self.scene.surfaces[name]
            if source.GetPointData().HasArray(FebioScene.ARRAY):
                mapper.SetScalarModeToUsePointFieldData()
            else:
                mapper.SetScalarModeToUseCellFieldData()
            mapper.SetScalarVisibility(key in values)
            if visible and key in values:
                shown.append(values[key])
        self._shown = {k: values[k] for k, a in self.actors.items() if a.GetVisibility() and k in values}
        self.range = d.fixed_range or _range(shown, d.robust_range, d.near_zero)
        if self.range is not None and variable is not None:
            self.lut.SetTableRange(*self.range)
            lines = [variable.name, *([] if d.measure == "value" else [d.measure]), *([f"@ {d.copy}"] if d.copy else [])]
            if baseline is not None:
                lines.append(f"change since t = {self.result.times[baseline]:g}")
            if unit := self.unit(variable):
                lines.append(f"[{unit}]")  # own line: long titles overflow the bar
            self.scalar_bar.SetTitle("\n".join(lines))
            self.scalar_bar.VisibilityOn()
        else:
            self.scalar_bar.VisibilityOff()

    def bounds(self) -> tuple[float, ...] | None:
        """Bounds of the visible blocks' nodes at the current state. VTK's own bounds
        would cover every node, since every block shares all points."""
        if self.scene is None:
            return None
        keys = [k for k, a in self.actors.items() if a.GetVisibility()]
        if not keys:
            return None
        from vtkmodules.util import numpy_support as ns

        xyz = ns.vtk_to_numpy(self.scene.points.GetData())[np.unique(np.concatenate([self.scene.block_nodes[k] for k in keys]))]
        lo, hi = xyz.min(0), xyz.max(0)
        return (lo[0], hi[0], lo[1], hi[1], lo[2], hi[2])

    def reset_camera(self, view: str = "anterior") -> None:
        """Fit the visible blocks; `view` "anterior" (looking along +y, z up), "superior"
        (looking down -z), "peak" (towards where the shown field is largest in
        magnitude, see `peak_direction`) or "keep" (current direction)."""
        b = self.bounds()
        if b is None:
            return
        cam = self.renderer.GetActiveCamera()
        center = np.array([(b[0] + b[1]) / 2, (b[2] + b[3]) / 2, (b[4] + b[5]) / 2])
        if view == "peak":
            toward = self.peak_direction()
            if toward is None:
                view = "anterior"
            else:
                up = (0.0, 0.0, 1.0) if abs(toward[2]) < 0.9 else (0.0, 1.0, 0.0)
                cam.SetFocalPoint(*center)
                cam.SetPosition(*(center + 100 * toward))
                cam.SetViewUp(*up)
        if view in ("anterior", "superior"):
            direction = {"anterior": ((0, -1, 0), (0, 0, 1)), "superior": ((0, 0, 1), (0, 1, 0))}[view]
            cam.SetFocalPoint(*center)
            cam.SetPosition(*(c + 100 * d for c, d in zip(center, direction[0], strict=True)))
            cam.SetViewUp(*direction[1])
        self.renderer.ResetCamera(*b)
        cam.OrthogonalizeViewUp()

    def peak_direction(self, top: float = 95.0) -> np.ndarray | None:
        """Unit vector from the shown blocks towards the camera that sees their top
        (100 - `top`)% of |field| values: for surface facets their mean outward normal
        (e.g. under the femoral cartilage for its contact patch), otherwise from the
        blocks' centre out through those values' centroid. None if nothing is shown."""
        if self.scene is None or self.result is None or not self._shown:
            return None
        from vtkmodules.util import numpy_support as ns

        xyz = ns.vtk_to_numpy(self.scene.points.GetData())
        threshold = np.percentile(np.abs(np.concatenate(list(self._shown.values()))), top)
        normals, hot_points = [], []
        for key, values in self._shown.items():
            conn = self.scene.connectivity(key)
            hot = np.abs(values) >= threshold
            if len(values) == len(conn):  # cell values
                corners = xyz[conn[hot]]
                hot_points.append(corners.mean(axis=1))
                if key.startswith("surface:") and len(corners):
                    normals.append(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]).sum(axis=0))
            else:  # point values at the block's nodes
                hot_points.append(xyz[self.scene.block_nodes[key][hot]])
        if normals and np.linalg.norm(n := np.sum(normals, axis=0)) > 0:
            return n / np.linalg.norm(n)
        pts = np.concatenate(hot_points) if hot_points else np.empty((0, 3))
        nodes = np.unique(np.concatenate([self.scene.block_nodes[k] for k in self._shown]))
        out = pts.mean(axis=0) - xyz[nodes].mean(axis=0) if len(pts) else np.zeros(3)
        return out / np.linalg.norm(out) if np.linalg.norm(out) > 0 else None

    def time(self, state: int) -> float:
        assert self.result is not None
        return self.result.times[state % self.result.n_states]


def _range(arrays: list[np.ndarray], robust: bool, near_zero: float | None = None) -> tuple[float, float] | None:
    """Colour range of the shown values. Robust: the 1st-99th percentiles of the values
    with |v| >= `near_zero` (default 1% of the largest |v|), keeping 0 as one end for
    one-signed fields, so the unloaded (near-zero) region is the low colour and the
    loaded region is spread over the scale instead of saturated. Otherwise min-max."""
    values = np.concatenate([a for a in arrays if len(a)]) if arrays else np.empty(0)
    if not len(values):
        return None
    if robust:
        floor = near_zero if near_zero is not None else 0.01 * float(np.abs(values).max())
        loaded = values[np.abs(values) >= floor]
        lo, hi = np.percentile(loaded if len(loaded) else values, [1, 99])
        if len(loaded) < len(values):  # near-zero values were left out: keep 0 in range
            lo, hi = min(lo, 0.0), max(hi, 0.0)
    else:
        lo, hi = values.min(), values.max()
    lo, hi = float(lo), float(hi)
    return (lo, hi) if hi > lo else (lo - 0.5, hi + 0.5)
