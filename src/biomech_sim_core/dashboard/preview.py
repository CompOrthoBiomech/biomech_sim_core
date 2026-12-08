"""Previews of artifacts that are not FEBio results (ADR-0014): text (logs, FEBio model
XML, JSON, YAML) and 3-D views of meshes and segmentations.

    panel = PreviewPanel(server)       # 3-D: meshes, surfaces, segmentations
    panel.controls(); panel.view()     # into a trame layout
    panel.load(path, artifact)         # or None to clear

Meshes are shown one actor per block (kneemesh's multi-block VTKHDF: one per
structure), optionally coloured by a point or cell array. Choosing an array shows only
the blocks that have values of it (as the results viewer does for a variable), e.g. a
contact pressure difference on the contact surfaces only. Signed arrays (below zero and
above, e.g. mesh-convergence differences) get a diverging scale centred on zero, and
"Hide below" leaves only the cells with large |values|, inside the mesh too, in a
transparent outline of their block. Segmentations are shown as
one smoothed surface per label, in the image's physical frame (origin, spacing and
direction applied), so they overlay the meshes built from them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np
import vtk
from trame.widgets import html
from trame.widgets import vtk as vtk_widgets
from trame.widgets import vuetify3 as v3

from ..models import Artifact, FileFormat, SegmentationMeta
from .shading import smooth_surface

#: Formats shown as text, and kinds whose files are text.
TABLE_FORMATS = {FileFormat.PARQUET}
TEXT_FORMATS = {FileFormat.TEXT, FileFormat.FEBIO_FEB, FileFormat.JSON, FileFormat.YAML, FileFormat.XDMF}
MESH_FORMATS = {FileFormat.VTU, FileFormat.VTP, FileFormat.VTK_LEGACY, FileFormat.STL, FileFormat.VTKHDF}
IMAGE_FORMATS = {FileFormat.NRRD, FileFormat.NIFTI, FileFormat.MHA}

#: Block colours: the dataviz reference categorical palette, in its fixed order; blocks
#: past the eighth are grey (their names are in the block list).
PALETTE = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
_NAN = (0.82, 0.82, 0.8)  # cells without a value


def preview_kind(artifact: Artifact) -> str | None:
    """ "text", "table", "mesh", "segmentation" or None (no preview)."""
    if artifact.format in TABLE_FORMATS:
        return "table"
    if artifact.format in TEXT_FORMATS:
        return "text"
    if artifact.format in MESH_FORMATS:
        return "mesh"
    if artifact.format in IMAGE_FORMATS and isinstance(artifact.metadata, SegmentationMeta):
        return "segmentation"
    return None


def read_text(f: BinaryIO, size: int, limit: int = 400_000) -> tuple[str, str]:
    """(text, note). Files over `limit` bytes show their first fifth and last four
    fifths of `limit` (logs end with what matters). Small JSON is pretty-printed."""
    with f:
        if size <= limit:
            data, note = f.read(), ""
        else:
            head = f.read(limit // 5)
            f.seek(size - (limit - limit // 5))
            tail = f.read()
            data = head + f"\n\n… {size - len(head) - len(tail):,} bytes not shown …\n\n".encode() + tail
            note = f"showing the first {len(head):,} and last {len(tail):,} of {size:,} bytes"
    text = data.decode("utf-8", errors="replace")
    if not note and text.lstrip().startswith(("{", "[")):
        try:
            text = json.dumps(json.loads(text), indent=2)
        except ValueError:
            pass
    return text, note


def read_table(path: Path, limit: int = 500) -> tuple[list[dict[str, Any]], list[str], str]:
    """(first rows as JSON-safe dicts, columns, note) of a Parquet table."""
    import polars as pl

    lf = pl.scan_parquet(path)
    n = lf.select(pl.len()).collect().item()
    df = lf.head(limit).collect()
    rows = [{k: _cell(v) for k, v in r.items()} for r in df.iter_rows(named=True)]
    note = f"{n:,} rows × {df.width} columns" + (f"; showing the first {limit:,}" if n > limit else "")
    return rows, df.columns, note


def _cell(v: Any) -> Any:
    if isinstance(v, float):
        return float(f"{v:.6g}")
    if isinstance(v, (int, str, bool)) or v is None:
        return v
    return str(v)


def _reader(path: Path, fmt: FileFormat) -> vtk.vtkAlgorithm:
    readers = {
        FileFormat.VTU: vtk.vtkXMLUnstructuredGridReader,
        FileFormat.VTP: vtk.vtkXMLPolyDataReader,
        FileFormat.VTK_LEGACY: vtk.vtkDataSetReader,
        FileFormat.STL: vtk.vtkSTLReader,
        FileFormat.VTKHDF: vtk.vtkHDFReader,
    }
    reader = readers[fmt]()
    reader.SetFileName(str(path))
    reader.Update()
    return reader


def read_blocks(path: Path, fmt: FileFormat, name: str | None = None) -> dict[str, vtk.vtkDataSet]:
    """Name -> dataset; a single-dataset file is one block called `name`."""
    return {n: ds for n, _, ds in read_block_tree(path, fmt, name)}


def read_block_tree(path: Path, fmt: FileFormat, name: str | None = None) -> list[tuple[str, str, vtk.vtkDataSet]]:
    """(block name, structure, dataset) per non-empty block. The structure is the block's
    top-level group (kneemesh: femur, tibia, ...), so a structure's mesh, surfaces and
    node sets can share a colour. A single-dataset file is one block called `name`."""
    out = _reader(path, fmt).GetOutputDataObject(0)
    if not isinstance(out, vtk.vtkCompositeDataSet):
        single = name or path.stem
        return [(single, single, out)]
    leaves = [(p, ds) for p, ds in _leaves(out, ()) if ds.GetNumberOfCells()]
    names = _short_names([p for p, _ in leaves])
    return [(n, p[0] if p else n, ds) for n, (p, ds) in zip(names, leaves, strict=True)]


def _leaves(obj: vtk.vtkDataObject, path: tuple[str, ...]) -> list[tuple[tuple[str, ...], vtk.vtkDataSet]]:
    """Every dataset of a composite, with its path of block names (kneemesh's assembled
    mesh: <structure>/elements, <structure>/surfaces/<set>, <structure>/node_sets/<set>)."""
    if isinstance(obj, vtk.vtkDataSet):
        return [(path, obj)]
    out: list[tuple[tuple[str, ...], vtk.vtkDataSet]] = []
    if isinstance(obj, vtk.vtkMultiBlockDataSet):
        for i in range(obj.GetNumberOfBlocks()):
            meta = obj.GetMetaData(i) if obj.HasMetaData(i) else None
            name = meta.Get(vtk.vtkCompositeDataSet.NAME()) if meta is not None and meta.Has(vtk.vtkCompositeDataSet.NAME()) else None
            if (child := obj.GetBlock(i)) is not None:
                out += _leaves(child, (*path, str(name or f"block {i}")))
    elif isinstance(obj, vtk.vtkCompositeDataSet):  # partitioned collections etc.: their own names
        it = obj.NewIterator()
        it.InitTraversal()
        while not it.IsDoneWithTraversal():
            ds = it.GetCurrentDataObject()
            name = it.GetCurrentMetaData().Get(vtk.vtkCompositeDataSet.NAME()) if it.HasCurrentMetaData() else None
            if isinstance(ds, vtk.vtkDataSet):
                out.append(((*path, str(name or f"block {len(out)}")), ds))
            it.GoToNextItem()
    return out


def _short_names(paths: list[tuple[str, ...]]) -> list[str]:
    """Each path's shortest tail that no other path ends with: names that are unique
    stay as they are, repeated ones get their parents ("femur/elements",
    "surfaces/femur_surface" next to "node_sets/femur_surface")."""
    names = []
    for i, p in enumerate(paths):
        for k in range(1, len(p) + 1):
            if not any(q[-k:] == p[-k:] for j, q in enumerate(paths) if j != i):
                break
        names.append("/".join(p[-k:]) if p else f"block {i}")
    return names


#: SimpleITK ImageIO per format: blobs have no file extension to dispatch on.
_IMAGE_IO = {FileFormat.NRRD: "NrrdImageIO", FileFormat.NIFTI: "NiftiImageIO", FileFormat.MHA: "MetaImageIO"}


def segmentation_surfaces(path: Path, labels: dict[int, str], fmt: FileFormat = FileFormat.NRRD) -> dict[str, vtk.vtkPolyData]:
    """One smoothed surface per label present, in physical coordinates."""
    import SimpleITK as sitk
    from vtkmodules.util import numpy_support as ns

    reader = sitk.ImageFileReader()
    reader.SetImageIO(_IMAGE_IO[fmt])
    reader.SetFileName(str(path))
    img = reader.Execute()
    arr = sitk.GetArrayFromImage(img)  # (z, y, x)
    data = vtk.vtkImageData()
    data.SetDimensions(arr.shape[2], arr.shape[1], arr.shape[0])  # index space: origin 0, spacing 1
    data.GetPointData().SetScalars(ns.numpy_to_vtk(np.ascontiguousarray(arr.ravel()).astype(np.int32), deep=True))
    direction = np.asarray(img.GetDirection()).reshape(3, 3)
    affine = np.eye(4)
    affine[:3, :3] = direction @ np.diag(img.GetSpacing())
    affine[:3, 3] = img.GetOrigin()
    transform = vtk.vtkTransform()
    transform.SetMatrix(affine.ravel().tolist())
    out = {}
    for value in sorted(int(v) for v in np.unique(arr) if v > 0):
        contour = vtk.vtkDiscreteFlyingEdges3D()
        contour.SetInputData(data)
        contour.SetValue(0, value)
        smooth = vtk.vtkWindowedSincPolyDataFilter()
        smooth.SetInputConnection(contour.GetOutputPort())
        smooth.SetNumberOfIterations(15)
        smooth.SetPassBand(0.1)
        smooth.NormalizeCoordinatesOn()
        move = vtk.vtkTransformPolyDataFilter()
        move.SetInputConnection(smooth.GetOutputPort())
        move.SetTransform(transform)
        move.Update()
        out[labels.get(value, f"label {value}")] = move.GetOutput()
    return out


def _rgb(hex_colour: str) -> tuple[float, float, float]:
    r, g, b = (int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5))
    return r, g, b


class PreviewPanel:
    """A 3-D preview of a mesh or segmentation; state names start with `prefix`."""

    NONE = "(block colour)"

    def __init__(self, server: Any, prefix: str = "pv_") -> None:
        self.server, self.p = server, prefix
        self.state = server.state
        self.renderer = vtk.vtkRenderer()
        self.renderer.SetBackground(1.0, 1.0, 1.0)
        self.render_window = vtk.vtkRenderWindow()
        self.render_window.AddRenderer(self.renderer)
        self.render_window.OffScreenRenderingOn()
        interactor = vtk.vtkRenderWindowInteractor()
        interactor.SetRenderWindow(self.render_window)
        interactor.SetInteractorStyle(vtk.vtkInteractorStyleTrackballCamera())
        self.lut = vtk.vtkLookupTable()
        self.lut.SetNumberOfTableValues(256)
        self.lut.SetNanColor(*_NAN, 1.0)
        self._diverging: bool | None = None
        self._colours(False)
        self.bar = vtk.vtkScalarBarActor()
        self.bar.SetLookupTable(self.lut)
        self.bar.SetWidth(0.08)
        self.bar.SetHeight(0.5)
        self.bar.SetPosition(0.84, 0.2)
        self.bar.UnconstrainedFontSizeOn()
        for prop in (self.bar.GetTitleTextProperty(), self.bar.GetLabelTextProperty()):
            prop.SetColor(0.1, 0.1, 0.1)
            prop.ShadowOff()
            prop.ItalicOff()
        self.bar.VisibilityOff()
        self.renderer.AddViewProp(self.bar)
        # Legend of the block colours (one swatch per shown structure), when no array is shown.
        self.legend_lut = vtk.vtkLookupTable()
        self.legend_lut.IndexedLookupOn()
        self.legend = vtk.vtkScalarBarActor()
        self.legend.SetLookupTable(self.legend_lut)
        self.legend.SetPosition(0.78, 0.1)
        self.legend.SetWidth(0.2)
        self.legend.SetHeight(0.8)
        self.legend.SetMaximumWidthInPixels(260)
        self.legend.SetBarRatio(0.15)
        self.legend.DrawTickLabelsOff()
        self.legend.UnconstrainedFontSizeOn()
        prop = self.legend.GetAnnotationTextProperty()
        prop.SetColor(0.1, 0.1, 0.1)
        prop.ShadowOff()
        prop.ItalicOff()
        prop.SetFontSize(14)
        self.legend.VisibilityOff()
        self.renderer.AddViewProp(self.legend)
        self.structure: dict[str, str] = {}  # block -> its structure (top-level group)
        self.colours: dict[str, str] = {}  # structure -> its colour
        self.blocks: dict[str, vtk.vtkDataSet] = {}
        self.actors: dict[str, vtk.vtkActor] = {}
        self.outlines: dict[str, vtk.vtkActor] = {}  # the whole block, when low values are hidden
        self.surfaces: dict[str, vtk.vtkGeometryFilter] = {}
        self._view: Any = None
        self._set(
            loaded=False,
            blocks=[],
            visible=[],
            arrays=[],
            array=self.NONE,
            edges=False,
            opacity=1.0,
            hide_below=0,
            can_hide=False,
            robust=True,
            focus="",
            message="",
        )
        self._default_visible: list[str] = []  # the blocks shown when no array is chosen
        self._pinned_array: str | None = None  # set by focus(), which picks its own block
        self.state.change(*(self.k(n) for n in ("visible", "edges", "opacity", "hide_below", "robust")))(lambda **_: self.update())
        self.state.change(self.k("array"))(lambda **_: self.on_array())

    def k(self, name: str) -> str:
        return self.p + name

    def get(self, name: str) -> Any:
        return self.state[self.k(name)]

    def _set(self, **values: Any) -> None:
        self.state.update({self.k(n): v for n, v in values.items()})

    def load(self, path: Path | None, artifact: Artifact | None = None) -> None:
        for actor in (*self.actors.values(), *self.outlines.values()):
            self.renderer.RemoveActor(actor)
        self.actors, self.outlines, self.surfaces, self.blocks = {}, {}, {}, {}
        self._set(hide_below=0, can_hide=False, focus="")
        if path is None or artifact is None:
            self._set(loaded=False, blocks=[], visible=[], arrays=[], message="")
            self.bar.VisibilityOff()
            self.legend.VisibilityOff()
            self._render()
            return
        try:
            if preview_kind(artifact) == "segmentation":
                assert isinstance(artifact.metadata, SegmentationMeta)
                self.blocks = dict(segmentation_surfaces(path, artifact.metadata.labels, artifact.format))
                structure = {n: n for n in self.blocks}
            else:
                tree = read_block_tree(path, artifact.format, artifact.name)
                self.blocks = {n: ds for n, _, ds in tree}
                structure = {n: group for n, group, _ in tree}
        except (RuntimeError, OSError, ValueError, KeyError, ImportError) as exc:  # say so instead of failing the app
            self._set(loaded=False, message=f"cannot preview: {exc}")
            self._render()
            return
        # One colour per structure (its mesh, surfaces and node sets alike), in order of
        # appearance; the palette repeats rather than running out.
        groups = list(dict.fromkeys(structure.values()))
        self.structure = structure
        self.colours = {g: PALETTE[i % len(PALETTE)] for i, g in enumerate(groups)}
        for name, ds in self.blocks.items():
            colour = self.colours[structure[name]]
            surface, normals = smooth_surface(ds)
            mapper = vtk.vtkPolyDataMapper()
            mapper.SetInputConnection(normals.GetOutputPort())
            mapper.SetLookupTable(self.lut)
            mapper.UseLookupTableScalarRangeOn()
            mapper.ScalarVisibilityOff()
            actor = vtk.vtkActor()
            actor.SetMapper(mapper)
            actor.GetProperty().SetColor(*_rgb(colour))
            self.renderer.AddActor(actor)
            self.actors[name], self.surfaces[name] = actor, surface
            _, whole = smooth_surface(ds)
            outline_mapper = vtk.vtkPolyDataMapper()
            outline_mapper.SetInputConnection(whole.GetOutputPort())
            outline_mapper.ScalarVisibilityOff()
            outline = vtk.vtkActor()
            outline.SetMapper(outline_mapper)
            outline.GetProperty().SetColor(0.5, 0.5, 0.5)
            outline.GetProperty().SetOpacity(0.12)
            outline.VisibilityOff()
            self.renderer.AddActor(outline)
            self.outlines[name] = outline
        arrays = sorted(
            {
                f"{where}:{data.GetArrayName(j)}"
                for ds in self.blocks.values()
                for where, data in (("point", ds.GetPointData()), ("cell", ds.GetCellData()))
                for j in range(data.GetNumberOfArrays())
                if data.GetArrayName(j) and data.GetArray(j) is not None
            }
        )
        # Multi-block meshes (kneemesh) hold each structure's mesh plus its named surface
        # and node sets, which overlap it: start with the structures' meshes only (kneemesh's
        # <structure>/elements: solids and shell bones), else the volume blocks.
        elements = [n for n in self.blocks if n.rsplit("/", 1)[-1] == "elements"]
        volumes = [n for n, ds in self.blocks.items() if ds.GetNumberOfCells() and ds.GetCell(0).GetCellDimension() == 3]
        self._default_visible = elements or volumes or list(self.blocks)
        self._pinned_array = None
        self._set(
            loaded=True,
            blocks=list(self.blocks),
            visible=self._default_visible,
            arrays=[self.NONE, *arrays],
            array=self.NONE,
        )
        self.update()
        self.reset_camera()

    def _colours(self, diverging: bool) -> None:
        """Blue - light grey - red for signed arrays, else blue to red through the hues."""
        if diverging == self._diverging:
            return
        self._diverging = diverging
        n = self.lut.GetNumberOfTableValues()
        ramp = vtk.vtkColorTransferFunction()
        if diverging:
            ramp.SetColorSpaceToLab()
            for x, colour in ((0.0, "#104281"), (0.25, "#2a78d6"), (0.5, "#f0efec"), (0.75, "#e34948"), (1.0, "#7d1a1a")):
                ramp.AddRGBPoint(x, *_rgb(colour))
        else:
            ramp.SetColorSpaceToHSV()
            ramp.HSVWrapOff()
            ramp.AddHSVPoint(0.0, 0.667, 1.0, 1.0)
            ramp.AddHSVPoint(1.0, 0.0, 1.0, 1.0)
        for i in range(n):
            self.lut.SetTableValue(i, *ramp.GetColor(i / (n - 1)), 1.0)

    def on_array(self) -> None:
        """A newly chosen array: show only the blocks that have values of it (as the results
        viewer shows only a variable's domains or surfaces), e.g. a meniscal QoI's
        difference map on the menisci. No array: the default blocks. Blocks can still be
        added or removed by hand afterwards."""
        array = self.get("array") or self.NONE
        if array == self._pinned_array:  # focus() chose the block itself
            self._pinned_array = None
        elif self.blocks:
            self._set(visible=self.blocks_with(array) or self._default_visible)
        self.update()

    def blocks_with(self, array: str) -> list[str]:
        """The blocks with at least one finite value of `array` ("cell:<name>" / "point:<name>")."""
        found = []
        for block in self.blocks:
            v = self._values(block, array)
            if v is not None and np.isfinite(v).any():
                found.append(block)
        return found

    def _values(self, block: str, array: str | None = None) -> np.ndarray | None:
        """An array of a block (default: the shown one; magnitude of vectors), NaN where it
        has no value."""
        from vtkmodules.util import numpy_support as ns

        where, _, name = (array or self.get("array") or self.NONE).partition(":")
        data = self.blocks[block].GetPointData() if where == "point" else self.blocks[block].GetCellData()
        arr = data.GetArray(name) if name else None
        if arr is None:
            return None
        v = ns.vtk_to_numpy(arr).astype(float)
        return v if v.ndim == 1 else np.linalg.norm(v, axis=1)

    def update(self) -> None:
        visible = set(self.get("visible") or [])
        where, _, name = (self.get("array") or self.NONE).partition(":")
        values = {block: v for block in self.actors if (v := self._values(block)) is not None}
        shown = [v[np.isfinite(v)] for block, v in values.items() if block in visible]
        pool = np.concatenate(shown) if shown else np.empty(0)
        limit = 0.0
        if pool.size:
            signed = bool(pool.min() < 0 < pool.max())
            robust = bool(self.get("robust"))
            if signed:
                hi = float(np.percentile(np.abs(pool), 99) if robust else np.abs(pool).max()) or 1.0
                lo = -hi
            else:
                lo, hi = (float(x) for x in (np.percentile(pool, (1, 99)) if robust else (pool.min(), pool.max())))
            self._colours(signed)
            self.lut.SetTableRange(lo, hi if hi > lo else lo + 1)
            limit = max(abs(lo), abs(hi)) * float(self.get("hide_below") or 0) / 100
        for block, actor in self.actors.items():
            hiding = limit > 0 and where == "cell" and block in values
            self.surfaces[block].SetInputData(self._above(block, values[block], limit) if hiding else self.blocks[block])
            self.outlines[block].SetVisibility(block in visible and hiding)
            actor.SetVisibility(block in visible)
            prop = actor.GetProperty()
            prop.SetEdgeVisibility(bool(self.get("edges")))
            prop.SetEdgeColor(0.25, 0.25, 0.25)
            prop.SetOpacity(float(self.get("opacity") or 1.0))
            mapper = actor.GetMapper()
            if block not in values:
                mapper.ScalarVisibilityOff()
                continue
            mapper.ScalarVisibilityOn()
            mapper.SelectColorArray(name)
            if where == "point":
                mapper.SetScalarModeToUsePointFieldData()
            else:
                mapper.SetScalarModeToUseCellFieldData()
            self.lut.SetVectorModeToMagnitude()  # no effect on scalars
        self._set(can_hide=where == "cell" and bool(values), message=self.shown_counts(visible))
        self.bar.SetTitle("relative difference" if name.startswith("rel_diff_") else name)  # long names do not fit
        self.bar.SetVisibility(bool(pool.size))
        self._legend([] if pool.size else [b for b in self.blocks if b in visible])
        self._render()

    def _legend(self, shown: list[str]) -> None:
        """Swatches of the shown blocks' structures, in their order, with their names."""
        groups = list(dict.fromkeys(self.structure.get(b, b) for b in shown))
        lut = self.legend_lut
        lut.ResetAnnotations()
        lut.SetNumberOfTableValues(max(len(groups), 1))
        for i, g in enumerate(groups):
            lut.SetTableValue(i, *_rgb(self.colours.get(g, PALETTE[0])), 1.0)
            lut.SetAnnotation(vtk.vtkVariant(i), g)
        lut.Build()
        # about 0.045 of the view's height per entry, so few entries are not stretched
        self.legend.SetHeight(min(0.8, 0.045 * len(groups) + 0.02))
        self.legend.SetPosition(0.78, 0.95 - self.legend.GetHeight())
        self.legend.SetVisibility(bool(groups))

    def legend_entries(self) -> list[tuple[str, tuple[float, float, float]]]:
        """(name, colour) of the legend's swatches, in order."""
        lut = self.legend_lut
        return (
            [(lut.GetAnnotation(i), lut.GetTableValue(i)[:3]) for i in range(lut.GetNumberOfAnnotatedValues())] if self.legend.GetVisibility() else []
        )

    def shown_counts(self, visible: set[str]) -> str:
        """What is drawn: the shown blocks' cells (after "Hide below") and nodes. Nodes
        shared by shown blocks (a mesh and its surface) count once when every shown block
        has kneemesh's global `node_id`."""
        from vtkmodules.util import numpy_support as ns

        shown = [self.surfaces[b].GetInput() for b in self.blocks if b in visible]
        n_cells = sum(ds.GetNumberOfCells() for ds in shown)
        ids = [ds.GetPointData().GetArray("node_id") for ds in shown]
        if shown and all(a is not None for a in ids):
            n_nodes = len(np.unique(np.concatenate([ns.vtk_to_numpy(a) for a in ids])))
        else:
            n_nodes = sum(ds.GetNumberOfPoints() for ds in shown)
        return f"{len(shown)} of {len(self.blocks)} block(s) shown: {n_nodes:,} nodes, {n_cells:,} cells"

    def _above(self, block: str, values: np.ndarray, limit: float) -> vtk.vtkDataSet:
        """The block's cells with |value| >= limit (cells without a value are left out)."""
        ids = vtk.vtkIdList()
        for i in np.flatnonzero(np.abs(values) >= limit):  # NaN compares False
            ids.InsertNextId(int(i))
        extract = vtk.vtkExtractCells()
        extract.SetInputData(self.blocks[block])
        extract.SetCellList(ids)
        extract.Update()
        return extract.GetOutput()

    def focus(self, block: str, array: str, label: str = "") -> None:
        """Show one block coloured by one array ("cell:<name>" / "point:<name>")."""
        if block not in self.blocks or array not in (self.get("arrays") or []):
            return
        if array != self.get("array"):
            self._pinned_array = array  # its change must not replace the block chosen here
        self._set(visible=[block], array=array, hide_below=0, focus=label)
        self.update()
        self.reset_camera()

    def reset_camera(self) -> None:
        self.renderer.ResetCamera()
        self._render()

    def _render(self) -> None:
        if self._view is not None:
            self._view.update()

    def controls(self) -> None:
        k = self.k
        with html.Div():
            html.Div(f"{{{{ {k('message')} }}}}", classes="text-caption mb-2")
            v3.VAlert(f"{{{{ {k('focus')} }}}}", v_if=k("focus"), density="compact", type="info", variant="tonal", classes="mb-2 text-caption")
            with html.Div(v_show=(k("loaded"),)):
                v3.VBtn(icon="mdi-crop-free", click=self.reset_camera, variant="tonal", size="small", classes="mb-2")
                v3.VSelect(label="Colour by", v_model=(k("array"),), items=(k("arrays"),), density="compact")
                with html.Div(v_show=(k("can_hide"),)):
                    html.Div(f"Hide cells below {{{{ {k('hide_below')} }}}}% of the colour range", classes="text-caption")
                    v3.VSlider(v_model=(k("hide_below"),), min=0, max=100, step=5, density="compact", hide_details=True)
                v3.VSwitch(label="Robust range (99th percentile)", v_model=(k("robust"),), density="compact", hide_details=True)
                v3.VSwitch(label="Edges", v_model=(k("edges"),), density="compact", hide_details=True)
                v3.VSlider(label="Opacity", v_model=(k("opacity"),), min=0.1, max=1.0, step=0.1, density="compact", hide_details=True)
                v3.VSelect(
                    label="Blocks", v_model=(k("visible"),), items=(k("blocks"),), multiple=True, chips=True, closable_chips=True, density="compact"
                )

    def view(self) -> None:
        self._view = vtk_widgets.VtkRemoteView(self.render_window, interactive_ratio=1)
