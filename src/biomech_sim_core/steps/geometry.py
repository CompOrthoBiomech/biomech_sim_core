"""kneemesh stages: segmentation -> B-rep/surfaces -> meshes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from kneemesh.config import BONE_STRUCTURES, STRUCTURE_SECTIONS, BrepMesh, LabelMapBrep
from kneemesh.pipeline import run_brep, run_mesh

from ..io.mesh import counts_by_dimension, describe_surface
from ..models import Artifact, CadMeta, CoordinateFrame, FileFormat, MeshMeta, SegmentationMeta
from ..workflow import ArtifactHandle, WorkflowContext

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
        arts: dict[str, Artifact] = {}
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


def _dimension(gmsh_name: str) -> int:
    """Topological dimension of a gmsh element name ("Hexahedron 8" -> 3)."""
    kind = gmsh_name.split()[0].lower()
    if kind in ("tetrahedron", "hexahedron", "prism", "pyramid"):
        return 3
    if kind in ("triangle", "quadrilateral"):
        return 2
    return 1 if kind == "line" else 0


def _summed(counts: Any) -> dict[int, int]:
    out: dict[int, int] = {}
    for c in counts:
        for d, n in c.items():
            out[d] = out.get(d, 0) + n
    return dict(sorted(out.items(), reverse=True))


def _quality(mesh: Any) -> dict[str, float]:
    stats = {}
    for name, values in mesh.quality.items():
        v = np.asarray(values, dtype=float)
        v = v[~np.isnan(v)]
        if v.size:
            stats[f"{name}_min"], stats[f"{name}_mean"] = float(v.min()), float(v.mean())
            stats[f"{name}_max"] = float(v.max())
    return stats


#: Key in the mesh params, read here and not passed to kneemesh: the quality gate.
MIN_SCALED_JACOBIAN = "min_scaled_jacobian"


class MeshQualityError(ValueError):
    """A structure's mesh has elements below its `min_scaled_jacobian`."""


def _gates(gate: Any, structures: Any) -> dict[str, float]:
    """Each structure's minimum scaled Jacobian, from `min_scaled_jacobian`: one number
    for every structure, or numbers by structure or kneemesh section (`cartilage`,
    `meniscus`, `femoral_cartilage`, ...), a structure's own name first. Structures
    it does not name are not checked."""
    if gate is None:
        return {}
    if isinstance(gate, int | float):
        return {s: float(gate) for s in structures}
    if not isinstance(gate, dict):
        raise TypeError(f"{MIN_SCALED_JACOBIAN} is a number or a mapping by structure or section, got {gate!r}")
    known = set(STRUCTURE_SECTIONS) | set(STRUCTURE_SECTIONS.values())
    if unknown := sorted(set(gate) - known):
        raise ValueError(f"{MIN_SCALED_JACOBIAN} names no kneemesh structure or section: {unknown}")
    out = {}
    for s in structures:
        key = s if s in gate else STRUCTURE_SECTIONS.get(s)
        if key in gate:
            out[s] = float(gate[key])
    return out


def _below(mesh: Any, limit: float) -> tuple[int, float]:
    """How many elements have a scaled Jacobian below limit, and the smallest."""
    v = np.asarray(mesh.quality.get("scaled_jacobian", []), dtype=float)
    v = v[~np.isnan(v)]
    return (int((v < limit).sum()), float(v.min())) if v.size else (0, float("nan"))


def mesh(ctx: WorkflowContext, subject: str, brep_handle: Path, params: dict[str, Any], out: Path) -> None:
    """kneemesh `run_mesh`. Per-structure meshes are written as .vtu (keeps the
    named sets); all structures are also assembled into one .vtkhdf.

    Quality gate (ADR-0024): `params["min_scaled_jacobian"]` (one number, or numbers by
    structure or kneemesh section) is the smallest element scaled Jacobian accepted.
    A structure with elements below it fails the step with `MeshQualityError`; its mesh
    is kept with the failed activity, to look at. Hexahedral paving can leave a few
    poor elements at any setting, so the remedy is a small change of that structure's
    sizes, which kneemesh >= 0.2.8 tries itself when the structure's section sets its
    own `min_scaled_jacobian`; the factor it used is in `MeshMeta.size_factors`. The
    key is recorded with the parameters but not passed to kneemesh."""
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
        kneemesh = {k: v for k, v in params.items() if k != MIN_SCALED_JACOBIAN}
        gates = _gates(params.get(MIN_SCALED_JACOBIAN), paths)
        cfg = BrepMesh.model_validate(
            {
                "output": "_{element_type}.vtu",
                **kneemesh,
                "breps": paths,
                "output_directory": out_dir,
                "assembled_mesh": assembled,
            }
        )
        meshes = run_mesh(cfg)
        # element_count is elements and boundary faces together: count them apart
        dims = {s: counts_by_dimension((_dimension(k), c) for k, c in (*m.elements.items(), *m.faces.items())) for s, m in meshes.items()}
        # lengths kneemesh scaled to reach a section's own min_scaled_jacobian
        factors: dict[str, float] = {s: float(m.size_factor) for s, m in sorted(meshes.items()) if m.size_factor != 1.0}
        failed = {}
        for structure, m in meshes.items():
            if (limit := gates.get(structure)) is None:
                continue
            n, worst = _below(m, limit)
            if n:
                failed[structure] = f"{structure}: {n} elements below {limit:g} (min {worst:.3f})"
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
                    cells_by_dimension=dims[structure][0],
                    points_by_dimension=dims[structure][1],
                    frame=LPS,
                    quality=_quality(m),
                    size_factors={structure: factors[structure]} if structure in factors else {},
                    structures=[structure],
                    node_sets=sorted(m.node_sets),
                    surface_sets=sorted(m.element_sets),
                ),
                keep_on_failure=structure in failed,
            )
        if failed:
            raise MeshQualityError(
                f"Scaled Jacobian below {MIN_SCALED_JACOBIAN} in "
                + "; ".join(failed.values())
                + ". Change that structure's sizes a little (e.g. perimeter_size), or set min_scaled_jacobian"
                " in its kneemesh section to let kneemesh try scaled sizes, and re-mesh (ADR-0024)"
            )
        arts["assembled"] = act.produce(
            assembled,
            name="assembled_mesh",
            format=FileFormat.VTKHDF,
            metadata=MeshMeta(
                n_points=sum(len(m.nodes) for m in meshes.values()),
                n_cells=sum(m.element_count for m in meshes.values()),
                cell_types=sorted({_CELL_NAMES.get(k, k) for m in meshes.values() for k in m.elements}),
                # structures do not share nodes: their counts add up
                cells_by_dimension=_summed(c for c, _ in dims.values()),
                points_by_dimension=_summed(p for _, p in dims.values()),
                frame=LPS,
                size_factors=factors,
                structures=sorted(meshes),
                node_sets=sorted(f"{s}_{n}" for s, m in meshes.items() for n in m.node_sets),
                surface_sets=sorted(f"{s}_{n}" for s, m in meshes.items() for n in m.element_sets),
            ),
        )
    ArtifactHandle(activity_id=act.id, artifacts=arts).write(out)
