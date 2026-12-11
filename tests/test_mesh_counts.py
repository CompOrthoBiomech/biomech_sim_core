"""Mesh metadata counts cells and points by topological dimension."""

from __future__ import annotations

import numpy as np
import pytest

from biomech_sim_core.models import MeshMeta

vtk = pytest.importorskip("vtk")


def test_counts_by_dimension_separates_elements_from_boundary_faces():
    from biomech_sim_core.io.mesh import counts_by_dimension

    hexes = np.array([[0, 1, 2, 3, 4, 5, 6, 7], [4, 5, 6, 7, 8, 9, 10, 11]])
    faces = np.array([[0, 1, 2, 3], [8, 9, 10, 11]])
    cells, points = counts_by_dimension([(3, hexes), (2, faces), (2, np.empty((0, 4), int))])
    assert cells == {3: 2, 2: 2}
    assert points == {3: 12, 2: 8}


def test_vtk_counts_match_and_meta_round_trips(tmp_path):
    from biomech_sim_core.io.mesh import describe_mesh

    grid = vtk.vtkUnstructuredGrid()
    pts = vtk.vtkPoints()
    for p in [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]:
        pts.InsertNextPoint(p)
    grid.SetPoints(pts)
    ids = vtk.vtkIdList()
    for cell_type, nodes in ((vtk.VTK_HEXAHEDRON, range(8)), (vtk.VTK_QUAD, (0, 1, 2, 3)), (vtk.VTK_QUAD, (4, 5, 6, 7))):
        ids.Reset()
        for n in nodes:
            ids.InsertNextId(n)
        grid.InsertNextCell(cell_type, ids)
    path = tmp_path / "m.vtu"
    w = vtk.vtkXMLUnstructuredGridWriter()
    w.SetFileName(str(path))
    w.SetInputData(grid)
    w.Write()
    meta = describe_mesh(path)
    assert (meta.n_cells, meta.cells_by_dimension, meta.points_by_dimension) == (3, {3: 1, 2: 2}, {3: 8, 2: 8})
    again = MeshMeta.model_validate_json(meta.model_dump_json())
    assert again.cells_by_dimension == {3: 1, 2: 2}


def test_older_mesh_metadata_still_validates():
    old = MeshMeta.model_validate({"kind": "mesh", "n_points": 10, "n_cells": 3, "cell_types": ["tet4"]})
    assert old.cells_by_dimension == {} and old.points_by_dimension == {}
