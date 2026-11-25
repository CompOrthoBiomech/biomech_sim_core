"""Previews of artifacts that are not FEBio results (ADR-0014): text (logs, FEBio model
XML, JSON, YAML) and 3-D views of meshes and segmentations.

    panel = PreviewPanel(server)       # 3-D: meshes, surfaces, segmentations
    panel.controls(); panel.view()     # into a trame layout
    panel.load(path, artifact)         # or None to clear

Meshes are shown one actor per block (kneemesh's multi-block VTKHDF: one per
structure), optionally coloured by a point or cell array. Segmentations are shown as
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

#: Formats shown as text, and kinds whose files are text.
TABLE_FORMATS = {FileFormat.PARQUET}
TEXT_FORMATS = {FileFormat.TEXT, FileFormat.FEBIO_FEB, FileFormat.JSON, FileFormat.YAML, FileFormat.XDMF}
MESH_FORMATS = {FileFormat.VTU, FileFormat.VTP, FileFormat.VTK_LEGACY, FileFormat.STL, FileFormat.VTKHDF}
IMAGE_FORMATS = {FileFormat.NRRD, FileFormat.NIFTI, FileFormat.MHA}

#: Block colours: the dataviz reference categorical palette, in its fixed order; blocks
#: past the eighth are grey (their names are in the block list).
PALETTE = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
_GREY = "#a0a09a"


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


def read_blocks(path: Path, fmt: FileFormat, name: str | None = None) -> dict[str, vtk.vtkDataSet]:
    """Name -> dataset; a single-dataset file is one block called `name`."""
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
    out = reader.GetOutputDataObject(0)
    if not isinstance(out, vtk.vtkCompositeDataSet):
        return {name or path.stem: out}
    blocks: dict[str, vtk.vtkDataSet] = {}
    it = out.NewIterator()
    it.InitTraversal()
    while not it.IsDoneWithTraversal():
        ds = it.GetCurrentDataObject()
        name = it.GetCurrentMetaData().Get(vtk.vtkCompositeDataSet.NAME()) if it.HasCurrentMetaData() else None
        if isinstance(ds, vtk.vtkDataSet) and ds.GetNumberOfCells():
            blocks[str(name or f"block {len(blocks)}")] = ds
        it.GoToNextItem()
    return blocks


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
    return tuple(int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5))  # type: ignore[return-value]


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
        self.lut.SetHueRange(0.667, 0.0)
        self.lut.Build()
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
        self.blocks: dict[str, vtk.vtkDataSet] = {}
        self.actors: dict[str, vtk.vtkActor] = {}
        self._view: Any = None
        self._set(loaded=False, blocks=[], visible=[], arrays=[], array=self.NONE, edges=False, opacity=1.0, message="")
        self.state.change(*(self.k(n) for n in ("visible", "array", "edges", "opacity")))(lambda **_: self.update())

    def k(self, name: str) -> str:
        return self.p + name

    def get(self, name: str) -> Any:
        return self.state[self.k(name)]

    def _set(self, **values: Any) -> None:
        self.state.update({self.k(n): v for n, v in values.items()})

    def load(self, path: Path | None, artifact: Artifact | None = None) -> None:
        for actor in self.actors.values():
            self.renderer.RemoveActor(actor)
        self.actors, self.blocks = {}, {}
        if path is None or artifact is None:
            self._set(loaded=False, blocks=[], visible=[], arrays=[], message="")
            self.bar.VisibilityOff()
            self._render()
            return
        try:
            if preview_kind(artifact) == "segmentation":
                assert isinstance(artifact.metadata, SegmentationMeta)
                self.blocks = dict(segmentation_surfaces(path, artifact.metadata.labels, artifact.format))
            else:
                self.blocks = read_blocks(path, artifact.format, artifact.name)
        except (RuntimeError, OSError, ValueError, KeyError, ImportError) as exc:  # say so instead of failing the app
            self._set(loaded=False, message=f"cannot preview: {exc}")
            self._render()
            return
        for i, (name, ds) in enumerate(self.blocks.items()):
            surface = vtk.vtkGeometryFilter()
            surface.SetInputData(ds)
            mapper = vtk.vtkPolyDataMapper()
            mapper.SetInputConnection(surface.GetOutputPort())
            mapper.SetLookupTable(self.lut)
            mapper.UseLookupTableScalarRangeOn()
            mapper.ScalarVisibilityOff()
            actor = vtk.vtkActor()
            actor.SetMapper(mapper)
            actor.GetProperty().SetColor(*_rgb(PALETTE[i] if i < len(PALETTE) else _GREY))
            self.renderer.AddActor(actor)
            self.actors[name] = actor
        arrays = sorted(
            {
                f"{where}:{data.GetArrayName(j)}"
                for ds in self.blocks.values()
                for where, data in (("point", ds.GetPointData()), ("cell", ds.GetCellData()))
                for j in range(data.GetNumberOfArrays())
                if data.GetArrayName(j) and data.GetArray(j) is not None
            }
        )
        n_cells = sum(ds.GetNumberOfCells() for ds in self.blocks.values())
        n_points = sum(ds.GetNumberOfPoints() for ds in self.blocks.values())
        # Multi-block meshes (kneemesh) hold the volume mesh plus its named surface sets,
        # which overlap it: start with the volume blocks only.
        volumes = [n for n, ds in self.blocks.items() if ds.GetNumberOfCells() and ds.GetCell(0).GetCellDimension() == 3]
        self._set(
            loaded=True,
            blocks=list(self.blocks),
            visible=volumes or list(self.blocks),
            arrays=[self.NONE, *arrays],
            array=self.NONE,
            message=f"{len(self.blocks)} block(s), {n_points:,} points, {n_cells:,} cells",
        )
        self.update()
        self.reset_camera()

    def update(self) -> None:
        visible = set(self.get("visible") or [])
        array = self.get("array") or self.NONE
        where, _, name = array.partition(":")
        lo, hi = np.inf, -np.inf
        for block, actor in self.actors.items():
            actor.SetVisibility(block in visible)
            prop = actor.GetProperty()
            prop.SetEdgeVisibility(bool(self.get("edges")))
            prop.SetEdgeColor(0.25, 0.25, 0.25)
            prop.SetOpacity(float(self.get("opacity") or 1.0))
            mapper = actor.GetMapper()
            data = self.blocks[block].GetPointData() if where == "point" else self.blocks[block].GetCellData()
            arr = data.GetArray(name) if array != self.NONE else None
            if arr is None:
                mapper.ScalarVisibilityOff()
                continue
            mapper.ScalarVisibilityOn()
            mapper.SelectColorArray(name)
            if where == "point":
                mapper.SetScalarModeToUsePointFieldData()
            else:
                mapper.SetScalarModeToUseCellFieldData()
            if arr.GetNumberOfComponents() > 1:
                self.lut.SetVectorModeToMagnitude()
            if block in visible:
                r = arr.GetRange(-1 if arr.GetNumberOfComponents() > 1 else 0)
                lo, hi = min(lo, r[0]), max(hi, r[1])
        if np.isfinite(lo):
            self.lut.SetTableRange(lo, hi if hi > lo else lo + 1)
            self.bar.SetTitle(name)
            self.bar.VisibilityOn()
        else:
            self.bar.VisibilityOff()
        self._render()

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
            with html.Div(v_show=(k("loaded"),)):
                v3.VBtn(icon="mdi-crop-free", click=self.reset_camera, variant="tonal", size="small", classes="mb-2")
                v3.VSelect(label="Colour by", v_model=(k("array"),), items=(k("arrays"),), density="compact")
                v3.VSwitch(label="Edges", v_model=(k("edges"),), density="compact", hide_details=True)
                v3.VSlider(label="Opacity", v_model=(k("opacity"),), min=0.1, max=1.0, step=0.1, density="compact", hide_details=True)
                v3.VSelect(
                    label="Blocks", v_model=(k("visible"),), items=(k("blocks"),), multiple=True, chips=True, closable_chips=True, density="compact"
                )

    def view(self) -> None:
        self._view = vtk_widgets.VtkRemoteView(self.render_window, interactive_ratio=1)
