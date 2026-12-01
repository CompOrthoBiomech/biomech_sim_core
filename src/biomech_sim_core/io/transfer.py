"""Transfer FEBio element and surface data between meshes of the same geometry with
`vtkProbeFilter` (mesh convergence, ADR-0012). Requires the `mesh` extra.

A *source* block is one domain (`vtkUnstructuredGrid`) or surface (`vtkPolyData`) of a
coarser level's result in the reference (undeformed) configuration, with per-item data
(n_items, k). It is probed at the *targets*: the cell centres of the same domain or
surface of the reference (finest) level, so every level is compared on the same items.
Mapping in the reference configuration compares the same material points; the levels'
meshes are of the same B-rep, so their reference geometries differ only by
discretization.

Interpolation:

* `"point"` (default): the source's cell data are averaged to its nodes within the block
  (`vtkCellDataToPointData`; no smearing across domains) and interpolated with the
  cells' shape functions, as FEBio Studio shows element data. Smooth, so a field that
  has converged maps with a small interpolation error.
* `"cell"`: the value of the source cell containing the target (piecewise constant).
  No smoothing, but a converged field still differs by about one coarse element's
  gradient.

Tensors are interpolated component by component; measures (principal, effective) are
taken afterwards.

Targets outside the source - cell centres near a curved boundary that the coarser
faceting cuts off, or facet centres a little off a coarser surface - are snapped to the
closest point of the source (`vtkStaticCellLocator`) when that is within
`snap * the source's characteristic element size` (cube root of the mean cell volume,
square root of the mean facet area), and probed there. Targets further away are
reported as unmapped.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import numpy as np

if TYPE_CHECKING:
    import vtk

Interpolation = Literal["point", "cell"]
_SURFACE_TYPES = {3: 5, 4: 9}  # corner nodes per facet -> VTK_TRIANGLE / VTK_QUAD
_ARRAY = "data"


@dataclass(frozen=True)
class Probed:
    values: np.ndarray  # (n_targets, k); NaN where unmapped
    mapped: np.ndarray  # (n_targets,) bool
    snapped: np.ndarray  # (n_targets,) bool: mapped after snapping to the source
    max_snap_distance: float  # largest snap distance used (0 if none)


def block(points: np.ndarray, connectivity: np.ndarray, vtk_type: int | None = None) -> vtk.vtkDataSet:
    """A domain (`vtk_type` given: vtkUnstructuredGrid of that cell type) or a surface
    (vtkPolyData of triangles or quads, from the corner nodes) over `points`."""
    import vtk
    from vtkmodules.util import numpy_support as ns

    conn = np.ascontiguousarray(connectivity, dtype=np.int64)
    n, k = conn.shape
    cells = vtk.vtkCellArray()
    cells.SetData(
        ns.numpy_to_vtkIdTypeArray(np.arange(0, (n + 1) * k, k, dtype=np.int64), deep=True),
        ns.numpy_to_vtkIdTypeArray(conn.ravel(), deep=True),
    )
    pts = vtk.vtkPoints()
    pts.SetData(ns.numpy_to_vtk(np.ascontiguousarray(points, dtype=float), deep=True))
    if vtk_type is None:
        if k not in _SURFACE_TYPES:
            raise ValueError(f"a surface needs 3 or 4 corner nodes per facet, got {k}")
        poly = vtk.vtkPolyData()
        poly.SetPoints(pts)
        poly.SetPolys(cells)
        return poly
    grid = vtk.vtkUnstructuredGrid()
    grid.SetPoints(pts)
    grid.SetCells(vtk_type, cells)
    return grid


def centres_and_sizes(dataset: vtk.vtkDataSet) -> tuple[np.ndarray, np.ndarray]:
    """(n_cells, 3) parametric cell centres and (n_cells,) cell volumes (3-D cells) or
    areas (facets): the targets and their weights."""
    import vtk
    from vtkmodules.util import numpy_support as ns

    centres = vtk.vtkCellCenters()
    centres.SetInputData(dataset)
    centres.Update()
    sizes = vtk.vtkCellSizeFilter()
    sizes.SetInputData(dataset)
    sizes.Update()
    cd = sizes.GetOutput().GetCellData()
    size = ns.vtk_to_numpy(cd.GetArray("Volume" if isinstance(dataset, vtk.vtkUnstructuredGrid) else "Area"))
    return ns.vtk_to_numpy(centres.GetOutput().GetPoints().GetData()).astype(float), np.abs(size).astype(float)


def probe(source: vtk.vtkDataSet, data: np.ndarray, targets: np.ndarray, interpolation: Interpolation = "point", snap: float = 0.5) -> Probed:
    """Per-cell `data` (n_cells, k) or (n_cells,) of `source` at `targets` (n, 3)."""
    import vtk
    from vtkmodules.util import numpy_support as ns

    d = np.asarray(data, dtype=float).reshape(source.GetNumberOfCells(), -1)
    src = source.NewInstance()
    src.ShallowCopy(source)
    arr = ns.numpy_to_vtk(np.ascontiguousarray(d), deep=True)
    arr.SetName(_ARRAY)
    src.GetCellData().AddArray(arr)
    if interpolation == "point":
        c2p = vtk.vtkCellDataToPointData()
        c2p.SetInputData(src)
        c2p.PassCellDataOff()
        c2p.Update()
        src = c2p.GetOutput()

    def run(xyz: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        pts = vtk.vtkPoints()
        pts.SetData(ns.numpy_to_vtk(np.ascontiguousarray(xyz, dtype=float), deep=True))
        query = vtk.vtkPolyData()
        query.SetPoints(pts)
        f = vtk.vtkProbeFilter()
        f.SetInputData(query)
        f.SetSourceData(src)
        f.Update()
        pd = f.GetOutput().GetPointData()
        valid = ns.vtk_to_numpy(pd.GetArray(f.GetValidPointMaskArrayName())).astype(bool)
        return ns.vtk_to_numpy(pd.GetArray(_ARRAY)).reshape(len(xyz), -1).astype(float), valid

    values, mapped = run(targets)
    snapped = np.zeros(len(targets), dtype=bool)
    max_snap = 0.0
    if (missing := np.flatnonzero(~mapped)).size:
        _, size = centres_and_sizes(source)
        h = float(np.mean(size)) ** (1 / 3 if isinstance(source, vtk.vtkUnstructuredGrid) else 1 / 2)
        locator = vtk.vtkStaticCellLocator()
        locator.SetDataSet(src)
        locator.BuildLocator()
        nodal = ns.vtk_to_numpy(src.GetPointData().GetArray(_ARRAY)).reshape(src.GetNumberOfPoints(), -1) if interpolation == "point" else None
        # vtk.reference is mistyped in VTK's stubs
        cell_id: Any = vtk.reference(0)
        sub: Any = vtk.reference(0)
        dist2: Any = vtk.reference(0.0)
        sub_id: Any = vtk.reference(0)
        dist2_cell: Any = vtk.reference(0.0)
        closest = [0.0, 0.0, 0.0]
        pcoords, weights = [0.0, 0.0, 0.0], [0.0] * 27
        for i in missing:
            locator.FindClosestPoint(targets[i], closest, cell_id, sub, dist2)
            dist = dist2.get() ** 0.5
            if cell_id.get() < 0 or dist > snap * h:
                continue
            c = cell_id.get()
            if nodal is None:
                values[i] = d[c]
            else:  # the closest cell's shape functions at the closest point
                cell = src.GetCell(c)
                cell.EvaluatePosition(closest, [0.0, 0.0, 0.0], sub_id, pcoords, dist2_cell, weights)
                ids = [cell.GetPointId(j) for j in range(cell.GetNumberOfPoints())]
                values[i] = np.asarray(weights[: len(ids)]) @ nodal[ids]
            mapped[i] = snapped[i] = True
            max_snap = max(max_snap, dist)
    values[~mapped] = np.nan
    return Probed(values, mapped, snapped, max_snap)
