"""kneemesh stages: segmentation -> B-rep/surfaces -> meshes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from kneemesh.config import BONE_STRUCTURES, BrepMesh, LabelMapBrep
from kneemesh.pipeline import run_brep, run_mesh

from biomech_sim_core.io.mesh import describe_surface
from biomech_sim_core.models import CadMeta, CoordinateFrame, FileFormat, MeshMeta, SegmentationMeta
from biomech_sim_core.workflow import ArtifactHandle, WorkflowContext

#: kneemesh works in SimpleITK's LPS physical space, in mm.
LPS = CoordinateFrame(name="scanner", convention="LPS")

_MESH_FORMATS = {".vtu": FileFormat.VTU, ".vtkhdf": FileFormat.VTKHDF, ".msh": FileFormat.GMSH}

#: gmsh element names -> our short names
_CELL_NAMES = {
    "Tetrahedron 4": "tet4",
    "Tetrahedron 10": "tet10",
    "Hexahedron 8": "hex8",
    "Hexahedron 20": "hex20",
    "Hexahedron 27": "hex27",
    "Triangle 3": "tri3",
    "Triangle 6": "tri6",
    "Quadrilateral 4": "quad4",
    "Quadrilateral 9": "quad9",
}


def brep(ctx: WorkflowContext, subject: str, seg_handle: Path, params: dict[str, Any], out: Path) -> None:
    """kneemesh `run_brep`. `params` = LabelMapBrep settings *without* paths."""
    seg = ArtifactHandle.read(seg_handle).one("segmentation")
    if not isinstance(seg.metadata, SegmentationMeta):
        raise TypeError(f"expected a segmentation artifact, got kind={seg.metadata.kind!r}")
    labels = {name: value for value, name in seg.metadata.labels.items()}
    tracker = ctx.tracker()
    with tracker.activity(
        "kneemesh_brep",
        "geometry",
        subject_id=ctx.subject_id(subject),
        parameters=params,
        code_ref=f"{__name__}:brep",
    ) as act:
        seg_path = act.use(seg, role="segmentation")
        cfg = LabelMapBrep.model_validate(
            {
                **params,
                "label_map": seg_path,
                "labels": labels,
                "output_directory": act.workdir / "brep",
            }
        )
        run_brep(cfg)
        arts = {}
        for structure in cfg.structures:
            path = cfg.output_path(structure)
            if structure in BONE_STRUCTURES:
                arts[structure] = act.produce(
                    path,
                    name=f"{structure}_surface",
                    format=FileFormat.STL,
                    metadata=describe_surface(path, structure=structure, frame=LPS),
                )
            else:
                arts[structure] = act.produce(
                    path,
                    name=f"{structure}_brep",
                    format=FileFormat.BREP,
                    metadata=CadMeta(description=structure),
                )
    ArtifactHandle(activity_id=act.id, artifacts=arts).write(out)


def _quality(mesh: Any) -> dict[str, float]:
    stats = {}
    for name, values in mesh.quality.items():
        v = np.asarray(values, dtype=float)
        v = v[~np.isnan(v)]
        if v.size:
            stats[f"{name}_min"], stats[f"{name}_mean"] = float(v.min()), float(v.mean())
            stats[f"{name}_max"] = float(v.max())
    return stats


def mesh(ctx: WorkflowContext, subject: str, brep_handle: Path, params: dict[str, Any], out: Path) -> None:
    """kneemesh `run_mesh`. Per-structure meshes are written as .vtu (keeps the
    named sets); all structures are also assembled into one .vtkhdf."""
    breps = ArtifactHandle.read(brep_handle).artifacts
    tracker = ctx.tracker()
    with tracker.activity(
        "kneemesh_mesh",
        "meshing",
        subject_id=ctx.subject_id(subject),
        parameters=params,
        code_ref=f"{__name__}:mesh",
    ) as act:
        paths = {s: act.use(a, role=f"brep:{s}") for s, a in breps.items()}
        out_dir = act.workdir / "mesh"
        assembled = out_dir / "assembled.vtkhdf"
        cfg = BrepMesh.model_validate(
            {
                "output": "_{element_type}.vtu",
                **params,
                "breps": paths,
                "output_directory": out_dir,
                "assembled_mesh": assembled,
            }
        )
        meshes = run_mesh(cfg)
        arts = {}
        for structure, m in meshes.items():
            path = cfg.output_path(structure)
            arts[structure] = act.produce(
                path,
                name=f"{structure}_mesh",
                format=_MESH_FORMATS.get(path.suffix, FileFormat.OTHER),
                metadata=MeshMeta(
                    n_points=len(m.nodes),
                    n_cells=m.element_count,
                    cell_types=sorted(_CELL_NAMES.get(k, k) for k in m.elements),
                    frame=LPS,
                    quality=_quality(m),
                    structures=[structure],
                    node_sets=sorted(m.node_sets),
                    surface_sets=sorted(m.element_sets),
                ),
            )
        arts["assembled"] = act.produce(
            assembled,
            name="assembled_mesh",
            format=FileFormat.VTKHDF,
            metadata=MeshMeta(
                n_points=sum(len(m.nodes) for m in meshes.values()),
                n_cells=sum(m.element_count for m in meshes.values()),
                cell_types=sorted({_CELL_NAMES.get(k, k) for m in meshes.values() for k in m.elements}),
                frame=LPS,
                structures=sorted(meshes),
                node_sets=sorted(f"{s}_{n}" for s, m in meshes.items() for n in m.node_sets),
                surface_sets=sorted(f"{s}_{n}" for s, m in meshes.items() for n in m.element_sets),
            ),
        )
    ArtifactHandle(activity_id=act.id, artifacts=arts).write(out)
