"""Describe surfaces/meshes with VTK. Requires the `mesh` extra.

Canonical formats: VTP (surfaces), VTU (volume meshes), VTKHDF or XDMF+HDF5
for large/time-varying fields. STL accepted at ingest, converted to VTP.
"""

from __future__ import annotations

from pathlib import Path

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
    return MeshMeta(
        n_points=data.GetNumberOfPoints(),
        n_cells=data.GetNumberOfCells(),
        cell_types=sorted(_VTK_CELL_NAMES.get(t, f"vtk{t}") for t in types),
        frame=kw.pop("frame", CoordinateFrame()),
        **kw,
    )
