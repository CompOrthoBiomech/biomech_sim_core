"""Describe surfaces/meshes with VTK. Requires the `mesh` extra.

Canonical formats: VTP (surfaces), VTU (volume meshes), VTKHDF or XDMF+HDF5
for large/time-varying fields. STL accepted at ingest, converted to VTP.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import numpy as np

from ..models import CoordinateFrame, MeshMeta, SurfaceMeta

# VTK cell type id -> short name used in MeshMeta.cell_types
_VTK_CELL_NAMES = {
    5: "tri3",
    9: "quad4",
    10: "tet4",
    12: "hex8",
    13: "penta6",
    22: "tri6",
    23: "quad8",
    24: "tet10",
    25: "hex20",
    28: "quad9",
    29: "hex27",
}


def counts_by_dimension(cells: Iterable[tuple[int, np.ndarray]]) -> tuple[dict[int, int], dict[int, int]]:
    """({dimension: cells}, {dimension: distinct points}) from (dimension, connectivity)
    pairs; connectivity is (n, nodes per cell) point indices."""
    n_cells: dict[int, int] = {}
    points: dict[int, list[np.ndarray]] = {}
    for dim, conn in cells:
        conn = np.asarray(conn)
        if not len(conn):
            continue
        n_cells[dim] = n_cells.get(dim, 0) + len(conn)
        points.setdefault(dim, []).append(conn.ravel())
    return dict(sorted(n_cells.items(), reverse=True)), {d: len(np.unique(np.concatenate(p))) for d, p in sorted(points.items(), reverse=True)}


def vtk_counts_by_dimension(data) -> tuple[dict[int, int], dict[int, int]]:
    """counts_by_dimension of a VTK dataset, of any cell types."""
    import vtk

    utilities = getattr(vtk, "vtkCellTypeUtilities", vtk.vtkCellTypes)  # VTK >= 9.6 / older
    cells: dict[int, int] = {}
    points: dict[int, set[int]] = {}
    ids = vtk.vtkIdList()
    for i in range(data.GetNumberOfCells()):
        dim = utilities.GetDimension(data.GetCellType(i))
        data.GetCellPoints(i, ids)
        cells[dim] = cells.get(dim, 0) + 1
        points.setdefault(dim, set()).update(ids.GetId(k) for k in range(ids.GetNumberOfIds()))
    return dict(sorted(cells.items(), reverse=True)), {d: len(p) for d, p in sorted(points.items(), reverse=True)}


def _read(path: Path):
    import vtk

    suffix = path.suffix.lower()
    reader = {
        ".vtp": vtk.vtkXMLPolyDataReader,
        ".vtu": vtk.vtkXMLUnstructuredGridReader,
        ".stl": vtk.vtkSTLReader,
        ".vtkhdf": vtk.vtkHDFReader,  # multiblock (kneemesh assembled): TODO walk blocks
    }[suffix]()
    reader.SetFileName(str(path))
    reader.Update()
    return reader.GetOutput()


def describe_surface(path: Path, structure: str | None = None, **kw) -> SurfaceMeta:
    data = _read(Path(path))
    return SurfaceMeta(
        n_points=data.GetNumberOfPoints(),
        n_cells=data.GetNumberOfCells(),
        structure=structure,
        frame=kw.pop("frame", CoordinateFrame()),
        **kw,
    )


def describe_mesh(path: Path, **kw) -> MeshMeta:
    data = _read(Path(path))
    types = {data.GetCellType(i) for i in range(data.GetNumberOfCells())}
    cells, points = vtk_counts_by_dimension(data)
    return MeshMeta(
        n_points=data.GetNumberOfPoints(),
        n_cells=data.GetNumberOfCells(),
        cell_types=sorted(_VTK_CELL_NAMES.get(t, f"vtk{t}") for t in types),
        cells_by_dimension=cells,
        points_by_dimension=points,
        frame=kw.pop("frame", CoordinateFrame()),
        **kw,
    )
