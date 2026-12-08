"""Smooth shading for the dashboard's 3-D views.

VTK draws a quad as two triangles and, without point normals, shades each one flat, so
quad (and hex-face) meshes show their diagonals. `smooth_surface` extracts a dataset's
outer surface and adds point normals, averaged over the cells around each point. Edges
sharper than `FEATURE_ANGLE` keep separate normals, so the corners of cartilage blocks
and the cut ends of bones stay crisp. It is part of the pipeline, so moved points
(deformed states) and new inputs update the normals when the view renders.
"""

from __future__ import annotations

import vtk

#: Degrees between neighbouring faces above which an edge stays sharp.
FEATURE_ANGLE = 45.0


def smooth_surface(data: vtk.vtkDataObject | None = None) -> tuple[vtk.vtkGeometryFilter, vtk.vtkPolyDataNormals]:
    """(surface, normals): set the input on `surface` (`SetInputData`), connect a mapper to
    `normals`. Cell and point arrays pass through, for colouring."""
    surface = vtk.vtkGeometryFilter()
    if data is not None:
        surface.SetInputData(data)
    normals = vtk.vtkPolyDataNormals()
    normals.SetInputConnection(surface.GetOutputPort())
    normals.ComputePointNormalsOn()
    normals.ComputeCellNormalsOff()
    normals.SplittingOn()
    normals.SetFeatureAngle(FEATURE_ANGLE)
    normals.ConsistencyOff()  # keep each face's winding (outward from the mesh)
    normals.AutoOrientNormalsOff()
    return surface, normals
