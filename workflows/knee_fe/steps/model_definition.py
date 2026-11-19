"""STUDY-SPECIFIC: turn kneemesh meshes into a pyfebio Model.

This is where the science lives (materials, contact pairs, boundary conditions,
loading). Replace `build_model` for each study. The version here is a DEMO that
only exists so the whole workflow can run end to end: every structure gets a
neo-Hookean material; for a meniscus, the posterior horn is fixed and the anterior
horn is displaced. It is not a meaningful knee model.

Contract: `build_model(mesh_paths, params) -> pyfebio.model.Model`
  * mesh_paths: {structure: path to kneemesh .vtu}, node/element sets as point/cell
    arrays with 1 for members (see kneemesh docs, "Node and element sets").
  * params: the `febio.model` section of the config (recorded as provenance).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import meshio
import numpy as np
import pyfebio as feb

#: meshio cell type -> FEBio element type. Higher-order elements need node
#: reordering between VTK and FEBio conventions - add with care.
_SOLIDS = {"tetra": "tet4", "hexahedron": "hex8"}
_NOT_SETS = {"node_id", "element_id", "structure", "scaled_jacobian", "frobenius_aspect", "warp"}


def _add_structure(
    model: feb.model.Model,
    structure: str,
    path: Path,
    node_offset: int,
    elem_offset: int,
    params: dict[str, Any],
) -> tuple[int, int]:
    m = meshio.read(path)
    model.mesh_.add_node_domain(
        feb.mesh.numpy_to_nodes(m.points, name=structure, offset=node_offset)
    )
    n_elems = 0
    for block in m.cells:
        if block.type in _SOLIDS:
            model.mesh_.add_element_domain(
                feb.mesh.numpy_to_elements(
                    block.data + 1 + node_offset,
                    _SOLIDS[block.type],
                    name=structure,
                    offset=elem_offset + n_elems,
                )
            )
            n_elems += len(block.data)
        elif block.dim == 3:
            raise NotImplementedError(f"{structure}: element type {block.type!r} not mapped")
    for name, values in m.point_data.items():
        if name in _NOT_SETS:
            continue
        ids = np.flatnonzero(np.asarray(values).ravel() == 1) + 1 + node_offset
        if ids.size:
            model.mesh_.add_node_set(
                feb.mesh.NodeSet(name=f"{structure}_{name}", text=",".join(map(str, ids)))
            )
    mat = params.get("materials", {}).get(structure, params["default_material"])
    model.material_.add_material(
        feb.material.NeoHookean(
            name=structure,
            E=feb.material.MaterialParameter(text=mat["E"]),
            v=feb.material.MaterialParameter(text=mat["v"]),
        )
    )
    model.meshdomains_.add_solid_domain(feb.meshdomains.SolidDomain(name=structure, mat=structure))
    return node_offset + len(m.points), elem_offset + n_elems


def build_model(mesh_paths: dict[str, Path], params: dict[str, Any]) -> feb.model.Model:
    model = feb.model.Model()
    nodes = elems = 0
    for structure, path in sorted(mesh_paths.items()):
        nodes, elems = _add_structure(model, structure, path, nodes, elems, params)

    # DEMO loading: menisci - fix the posterior horn, displace the anterior horn.
    model.loaddata_.add_load_curve(
        feb.loaddata.LoadCurve(id=1, points=feb.loaddata.CurvePoints(points=["0,0", "1,1"]))
    )
    for structure in mesh_paths:
        if structure.endswith("meniscus"):
            model.boundary_.add_bc(
                feb.boundary.BCZeroDisplacement(
                    node_set=f"{structure}_posterior_horn", x_dof=1, y_dof=1, z_dof=1
                )
            )
            model.boundary_.add_bc(
                feb.boundary.BCPrescribedDisplacement(
                    node_set=f"{structure}_anterior_horn",
                    dof="z",
                    value=feb.boundary.Value(lc=1, text=params.get("demo_displacement_mm", -0.5)),
                )
            )
    model.output_.add_plotfile(
        feb.output.OutputPlotfile(
            all_vars=[
                feb.output.Var(type=v)
                for v in params.get("plot_variables", ["displacement", "stress"])
            ]
        )
    )
    return model
