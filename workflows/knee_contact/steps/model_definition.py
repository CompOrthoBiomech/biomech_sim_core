"""STUDY-SPECIFIC: femoral compression of a knee with menisci (pyfebio model).

Model (all parameters come from `febio.model` in config/config.yaml):
  * Femur and tibia: rigid bodies, as kneemesh meshed them (`<bone>.element_type`):
    tri3/tri6/quad4/quad8 shells, or tet4/tet10 solids. Each cartilage's
    `bone_side` nodes are attached to its bone with a rigid boundary condition.
  * Femoral cartilage, tibial cartilages, menisci: solids of any kneemesh element
    type (hex8, hex20, hex27, tet4, tet10; contact faces are the matching quad4,
    quad8, quad9, tri3, tri6), from E and v with
    `material_model`: coupled neo-Hookean, or uncoupled Mooney-Rivlin with c2 = 0
    (uncoupled neo-Hookean), c1 = G/2 and bulk modulus k. A structure with `fibers`
    (uncoupled only; the menisci) is transversely isotropic: an uncoupled solid
    mixture of that Mooney-Rivlin ground substance and tension-only
    `fiber-pow-linear-uncoupled` fibers (modulus E, toe power beta, toe end stretch
    lam0) along the circumferential direction. The fibers use FEBio's
    `<fiber type="local">1,2</fiber>`, so every element's local edge 1->2 must run
    circumferentially; kneemesh's swept hex menisci do, and this is checked
    (`biomech_sim_core.knee.meniscus.circumferential_axis`).
  * Meniscal horns: each horn's nodes are attached with a rigid BC to their own
    dummy rigid body, centred at the horn-node centroid. Dummy bodies have their
    rotations free (a pin at the centroid). Their translations are fixed, except
    that in "compress" they move down along e3 with the tibia's distraction, so the
    horns end up where they started relative to the tibia.
  * Contact: sliding-elastic, one interface per configured pair (primary first):
    menisci (primary) against the femoral and tibial cartilage and against the
    femur and tibia bone surfaces; femoral cartilage (primary) against each tibial
    cartilage. kneemesh gives one meniscus `body` set; it is split here into
    superior/inferior by the face normal relative to e3. A bone's `surface` is its
    whole shell, or the boundary of its solid mesh, wound outward. Each interface has
    its own copies of its two surfaces, <surface>@<other surface> (also the names in
    the plot file's surface data). `pairs` (optional) are defined in the compress
    and load steps; `global_pairs` at model level (all steps; with distraction they
    must not overlap initially). Each
    pair's overclosure on the mesh is printed at build time.
  * Grood & Suntay joint coordinate system (as in pyfebio's openknee_elastic
    example): tibia -e3- tibiaGhost -e2- femurGhost -e1- femur, cylindrical joints.
    The femur's e3 translation is driven with ordinary rigid-body BCs/loads (FEBio
    connectors don't carry prescribed values smoothly across steps). The other five
    DoFs (rotations, AP along e2, ML along e1) are held at 0 by `hold_with`:
    rigid_bc - plain rigid-body BCs; the AP/ML translations in
      `free_translations` are released in the steps in `free_in`, so the femur
      can settle to equilibrium on the contact surfaces. `prescribed_motion` (set by
      the mesh-convergence workflow, not the config) prescribes such released
      translations along a recorded path instead, so every mesh is compared in the
      same settled pose;
    joints - the joint chain, in the steps in `connectors_in` (free elsewhere).
  * Steps (each 1.0 of analysis time; "distract" is skipped when
    `distraction.enabled` is false, e.g. when kneemesh's B-rep overclosure removal
    has already moved the structures apart, and the other steps start 1.0 earlier):
      1. "distract", contact off: segmentations overlap slightly, so along e3 the
         tibia is lowered by the largest meniscus/tibia-side overclosure and the
         femur raised by the largest femur-side/meniscus overclosure, each measured
         on the mesh plus `distraction.clearance_mm`; if a femur-side/tibia-side
         pair (cartilage-cartilage) overlaps by more than their sum, the remainder
         is split between the two. The dummy horn bodies are fixed, so
         the menisci stay in place.
      2. "compress", contact on, displacement control: the dummy horn bodies move
         down along e3 by the tibia's distraction, back to their original pose
         relative to the tibia, and the femur is driven along e3 to
         `-compression.displacement_mm` relative to the original femur-tibia pose.
         So at the end of compress tibia, horns and femur are back in their
         segmented relative poses (whatever step 1 had to distract), and contact
         resolves the segmentations' overclosure.
      3. "load", load control: the femur's e3 displacement is released and a
         compressive rigid force along -e3 is ramped from 0 to
         `compression.force_N`.
    Each step has `time_steps` evenly spaced must points. They set dtmax and, with
    PLOT_MUST_POINTS, the plot output times. A step's `plot_level` overrides
    `solver.plot_level`, e.g. PLOT_NEVER in distract and compress to write only the
    load step (FEBio still writes the load step's start state, t = 2.0).

Contract: `build_model(mesh_paths, params) -> pyfebio.model.Model`
  * mesh_paths: {structure: path to kneemesh .vtu}: one solid cell block and its
    boundary faces, or (shell bones) one face block. Node sets are point arrays and
    face sets are cell arrays on the face cells, with 1 for members. Node order is
    VTK's; hex27 is permuted to FEBio's order here.
  * params: the `febio.model` section of the config (recorded as provenance).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import meshio
import numpy as np
import pyfebio as feb
from numpy.typing import NDArray
from scipy.spatial import KDTree

from biomech_sim_core.knee.meniscus import circumferential_axis

_NOT_SETS = {"node_id", "element_id", "structure", "scaled_jacobian", "frobenius_aspect", "warp"}

#: meshio (VTK) cell types -> FEBio element types.
_SOLIDS = {"tetra": "tet4", "tetra10": "tet10", "hexahedron": "hex8", "hexahedron20": "hex20", "hexahedron27": "hex27"}
_FACES = {"triangle": "tri3", "triangle6": "tri6", "quad": "quad4", "quad8": "quad8", "quad9": "quad9"}
#: FEBio shell element types (no quad9 shells in FEBio).
_SHELLS = {"tri3", "tri6", "quad4", "quad8"}
#: VTK -> FEBio node order where they differ: hex27 face-centre nodes (VTK: -x +x -y +y
#: -z +z; FEBio: -y +x +y -x -z +z). Checked with single-element FEBio runs; every
#: other type here, faces included, has the same order in both.
_TO_FEBIO = {"hex27": [*range(20), 22, 21, 23, 20, 24, 25, 26]}
#: Faces of each solid shape as local corner indices (orientation is fixed separately).
_CORNER_FACES = {
    "tet": np.array([[0, 1, 2], [0, 1, 3], [1, 2, 3], [0, 2, 3]]),
    "hex": np.array([[0, 1, 2, 3], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]]),
}
#: Node order of each face type (by node count) with its winding reversed. Linear
#: faces are simply reversed; quadratic ones keep corner 0 first so the mid-edge
#: nodes follow their edges (centre node last).
_FLIP = {
    3: [2, 1, 0],
    6: [0, 2, 1, 5, 4, 3],
    4: [3, 2, 1, 0],
    8: [0, 3, 2, 1, 7, 6, 5, 4],
    9: [0, 3, 2, 1, 7, 6, 5, 4, 8],
}
#: Face node count -> (FEBio facet type, pyfebio Surface field).
_FACET: dict[int, tuple[feb.mesh.ShellFEBioElementType, str]] = {
    3: ("tri3", "all_tri3"),
    6: ("tri6", "all_tri6"),
    4: ("quad4", "all_quad4"),
    8: ("quad8", "all_quad8"),
    9: ("quad9", "all_quad9"),
}


@dataclass
class Part:
    """One kneemesh structure, with node indices local to the part (0-based, VTK order)."""

    name: str
    points: NDArray[np.float64]
    node_offset: int
    solid: NDArray[np.int64] | None = None  # volume elements
    solid_type: str | None = None  # FEBio type, e.g. "hex20"
    shell: NDArray[np.int64] | None = None  # surface elements of a shell-meshed bone
    shell_type: str | None = None  # FEBio type, e.g. "tri3"
    node_sets: dict[str, NDArray[np.int64]] = field(default_factory=dict)
    face_sets: dict[str, NDArray[np.int64]] = field(default_factory=dict)  # outward faces, any facet type

    def ids(self, local: NDArray[np.int64]) -> NDArray[np.int64]:
        """FEBio (global, 1-based) node ids."""
        return local + 1 + self.node_offset

    def febio_solid(self) -> NDArray[np.int64]:
        """Solid connectivity as FEBio ids in FEBio node order."""
        assert self.solid is not None and self.solid_type is not None
        perm = _TO_FEBIO.get(self.solid_type)
        return self.ids(self.solid if perm is None else self.solid[:, perm])


def _corners(faces: NDArray[np.int64]) -> NDArray[np.int64]:
    """Corner nodes of tri (3, 6 nodes) or quad (4, 8, 9 nodes) faces."""
    return faces[:, :3] if faces.shape[1] in (3, 6) else faces[:, :4]


def _outward(faces: NDArray[np.int64], solid: NDArray[np.int64], solid_type: str, points: NDArray[np.float64]) -> NDArray[np.int64]:
    """Order each boundary face so its normal points out of the element it bounds."""
    shape = solid_type[:3]
    corners = solid[:, : 4 if shape == "tet" else 8]
    owner = {}
    for e, element in enumerate(corners):
        for face in element[_CORNER_FACES[shape]]:  # ty: ignore[invalid-argument-type]  # numpy stubs: rows of a 2-D array
            owner[tuple(sorted(face))] = e
    normals = _normals(faces, points)
    centroids = points[_corners(faces)].mean(1)
    out = faces.copy()
    flip = _FLIP[faces.shape[1]]
    for i, face in enumerate(_corners(faces)):
        e = owner.get(tuple(sorted(face)))  # ty: ignore[invalid-argument-type]
        if e is None:
            raise ValueError(f"face {faces[i].tolist()} is not a face of any {solid_type} element")
        if normals[i] @ (centroids[i] - points[corners[e]].mean(0)) < 0:
            out[i] = faces[i, flip]
    return out


def _normals(faces: NDArray[np.int64], points: NDArray[np.float64]) -> NDArray[np.float64]:
    """Unit normals of tri or quad faces, from their corners (quads: diagonal cross product)."""
    p = points[_corners(faces)]
    n = np.cross(p[:, 2] - p[:, 0], p[:, 3] - p[:, 1]) if p.shape[1] == 4 else np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    return n / np.linalg.norm(n, axis=1, keepdims=True)


def _enclosed_volume(faces: NDArray[np.int64], points: NDArray[np.float64]) -> float:
    """Signed volume enclosed by a closed surface (positive when wound outward), from its corners."""
    c = _corners(faces)
    tris = c if c.shape[1] == 3 else np.concatenate([c[:, [0, 1, 2]], c[:, [0, 2, 3]]])
    p = points[tris]
    return float(np.einsum("ij,ij->i", p[:, 0], np.cross(p[:, 1], p[:, 2])).sum() / 6)


def read_part(name: str, path: Path, node_offset: int) -> Part:
    m = meshio.read(path)
    part = Part(name=name, points=np.asarray(m.points, dtype=float), node_offset=node_offset)
    face_blocks: list[NDArray[np.int64]] = []
    face_types: set[str] = set()
    sets: dict[str, list[NDArray[np.int64]]] = {}
    for b, block in enumerate(m.cells):
        data = np.asarray(block.data, dtype=np.int64)
        if block.type in _SOLIDS:
            if part.solid is not None:
                raise NotImplementedError(f"{name}: more than one solid cell block")
            part.solid, part.solid_type = data, _SOLIDS[block.type]
        elif block.type in _FACES:
            face_blocks.append(data)
            face_types.add(_FACES[block.type])
            for set_name, arrays in m.cell_data.items():
                if set_name not in _NOT_SETS:
                    sets.setdefault(set_name, []).append(data[np.asarray(arrays[b]).ravel() == 1])
        else:
            raise NotImplementedError(f"{name}: cell type {block.type!r} not handled")
    for set_name, values in m.point_data.items():
        if set_name not in _NOT_SETS:
            part.node_sets[set_name] = np.flatnonzero(np.asarray(values).ravel() == 1)
    if part.solid is None:
        # Shell mesh (bones): the whole closed shell is face set "surface", wound
        # outward (kneemesh bone surfaces come wound inward: negative enclosed volume).
        if len(face_types) != 1:
            raise ValueError(f"{name}: a shell mesh needs one face type, got {sorted(face_types)}")
        part.shell, (part.shell_type,) = np.concatenate(face_blocks), face_types
        outward = _enclosed_volume(part.shell, part.points) > 0
        part.face_sets["surface"] = part.shell if outward else part.shell[:, _FLIP[part.shell.shape[1]]]
    else:
        for set_name, blocks in sets.items():
            faces = np.concatenate(blocks)
            if len(faces):
                part.face_sets[set_name] = _outward(faces, part.solid, part.solid_type or "", part.points)
    return part


def _split_meniscus(part: Part, up: NDArray[np.float64]) -> None:
    """Add `superior`/`inferior` face sets: the `body` faces facing up/down."""
    body = part.face_sets["body"]
    facing_up = _normals(body, part.points) @ up > 0
    part.face_sets["superior"], part.face_sets["inferior"] = body[facing_up], body[~facing_up]


def _penetration_lift(nodes: NDArray[np.float64], faces_part: Part, faces_set: str, lift: NDArray[np.float64]) -> float:
    """Translation of `nodes` along `lift` (mm) that brings them out from behind the faces.

    A node behind a face (negative signed distance along its outward normal n) is
    cleared once t * (n . lift) >= depth. Faces nearly parallel to `lift` are
    clamped so a grazing overlap cannot demand an unbounded lift.
    """
    faces = faces_part.face_sets[faces_set]
    centers = faces_part.points[faces].mean(1)
    normals = _normals(faces, faces_part.points)
    dist, j = KDTree(centers).query(nodes)
    depth = -np.einsum("ij,ij->i", nodes - centers[j], normals[j])
    hit = (depth > 0) & (dist < 2.0)
    if not hit.any():
        return 0.0
    return float(np.max(depth[hit] / np.clip(normals[j][hit] @ lift, 0.3, None)))


def _overclosure(upper: Part, upper_set: str, lower: Part, lower_set: str, up: NDArray[np.float64]) -> float:
    """Translation of `upper` along `up` (mm) that separates two surfaces, checked both
    ways (upper nodes behind lower faces, and lower nodes behind upper faces) so it
    holds whichever surface is the contact primary."""
    upper_nodes = upper.points[np.unique(upper.face_sets[upper_set])]
    lower_nodes = lower.points[np.unique(lower.face_sets[lower_set])]
    return max(_penetration_lift(upper_nodes, lower, lower_set, up), _penetration_lift(lower_nodes, upper, upper_set, -up))


def _material(name: str, kind: str, mat: dict[str, Any]) -> feb.material.NeoHookean | feb.material.MooneyRivlinUC | feb.material.SolidMixtureUC:
    """Soft-tissue material from E and v (MPa): coupled neo-Hookean, or uncoupled
    Mooney-Rivlin with c2 = 0, c1 = G/2 and bulk modulus k; with `fibers`, that
    Mooney-Rivlin plus circumferential tension-only fibers (uncoupled solid mixture)."""
    E, v = float(mat["E"]), float(mat["v"])
    fibers = mat.get("fibers")
    if kind == "neo-Hookean":
        if fibers:
            raise ValueError(f"{name}: fibers need material_model uncoupled-Mooney-Rivlin")
        return feb.material.NeoHookean(name=name, E=feb.material.MaterialParameter(text=E), v=feb.material.MaterialParameter(text=v))
    if kind == "uncoupled-Mooney-Rivlin":
        G, K = E / (2 * (1 + v)), E / (3 * (1 - 2 * v))

        def ground(name: str | None = None) -> feb.material.MooneyRivlinUC:
            return feb.material.MooneyRivlinUC(
                name=name,
                c1=feb.material.MaterialParameter(text=G / 2),
                c2=feb.material.MaterialParameter(text=0.0),
                k=feb.material.MaterialParameter(text=K),
            )

        if not fibers:
            return ground(name)
        mixture = feb.material.SolidMixtureUC(name=name, k=feb.material.MaterialParameter(text=K))
        mixture.add_solid(ground())
        mixture.add_solid(
            feb.material.FiberToeLinearUC(
                E=feb.material.MaterialParameter(text=float(fibers["E"])),
                beta=feb.material.MaterialParameter(text=float(fibers["beta"])),
                lam0=feb.material.MaterialParameter(text=float(fibers["lam0"])),
                fiber=feb.material.FiberLocal(text="1,2"),  # local edge 1->2: circumferential (checked)
            )
        )
        return mixture
    raise ValueError(f"material_model must be 'neo-Hookean' or 'uncoupled-Mooney-Rivlin', got {kind!r}")


def _check_circumferential_edge(part: Part) -> None:
    """Fibers along local edge 1->2 need that edge to run circumferentially in every element."""
    if part.solid is None or part.solid_type not in ("hex8", "hex20", "hex27"):
        raise ValueError(f"{part.name}: circumferential fibers need a hex mesh, got {part.solid_type}")
    axis = circumferential_axis(part.solid[:, :8])  # corners: same order in VTK and FEBio
    if (bad := int((axis != 0).sum())) > 0:
        raise ValueError(f"{part.name}: local edge 1->2 is not circumferential in {bad} of {len(axis)} elements")


_QN_METHODS = {
    "full-Newton": feb.control.FullNewtonMethod,
    "Broyden": feb.control.BroydenMethod,
    "BFGS": feb.control.BFGSMethod,
}


def _control(time_steps: int, step_size: float, solver: dict[str, Any], plot_level: str) -> feb.control.Control:
    """Static step with line search; dtmax follows the must-point curve (load curve 4).
    `solver`: qn_method (full-Newton | Broyden | BFGS), max_refs (stiffness
    reformations per time step), max_retries."""
    method = solver["qn_method"]
    if method not in _QN_METHODS:
        raise ValueError(f"solver.qn_method must be one of {sorted(_QN_METHODS)}, got {method!r}")
    return feb.control.Control(
        time_steps=time_steps,
        step_size=step_size,
        plot_level=plot_level,  # ty: ignore[invalid-argument-type]  # validated by pyfebio
        solver=feb.control.SolidSolver(qn_method=_QN_METHODS[method](), lsiter=10, max_refs=int(solver["max_refs"])),
        time_stepper=feb.control.TimeStepper(dtmax=feb.control.TimeStepValue(lc=4), max_retries=int(solver["max_retries"])),
    )


def _vec(v: NDArray[np.float64]) -> str:
    return ",".join(f"{c:.10g}" for c in v)


def _surface(name: str, part: Part, set_name: str) -> feb.mesh.Surface:
    faces = part.face_sets[set_name]
    facet, field_name = _FACET[faces.shape[1]]
    # model_validate: the field is chosen at run time, and numpy_to_surface_list is typed
    # as a list of any facet type, not the one that field takes.
    return feb.mesh.Surface.model_validate({"name": name, field_name: feb.mesh.numpy_to_surface_list(part.ids(faces), facet)})


def build_model(mesh_paths: dict[str, Path], params: dict[str, Any]) -> feb.model.Model:
    bones: dict[str, dict[str, Any]] = params["bones"]
    missing = (set(bones) | set(params["materials"])) - set(mesh_paths)
    if missing:
        raise ValueError(f"config names structures with no mesh: {sorted(missing)}")

    parts: dict[str, Part] = {}
    offset = 0
    for name in sorted(mesh_paths):
        parts[name] = read_part(name, mesh_paths[name], offset)
        offset += len(parts[name].points)

    gs = params["grood_suntay"]
    e1, e2, e3 = (np.asarray(gs[k], dtype=float) / np.linalg.norm(gs[k]) for k in ("e1", "e2", "e3"))
    up = e3  # compression is along -e3
    femur_c, tibia_c = (parts[b].points.mean(0) for b in ("femur", "tibia"))
    if (femur_c - tibia_c) @ up <= 0:
        raise ValueError(f"grood_suntay.e3 {e3.tolist()} does not point from the tibia toward the femur")
    for name, part in parts.items():
        if name.endswith("meniscus"):
            _split_meniscus(part, up)

    model = feb.model.Model()
    mat_ids: dict[str, int] = {}
    elem_offset = 0
    for name, part in parts.items():
        model.mesh_.add_node_domain(feb.mesh.numpy_to_nodes(part.points, name=name, offset=part.node_offset))
        if name in bones:
            # Rigid body: a shell (tri3/tri6/quad4/quad8) or a tet4/tet10 solid.
            model.material_.add_material(feb.material.RigidBody(name=name, center_of_mass=",".join(f"{c:.6g}" for c in part.points.mean(0))))
            if part.shell is not None and part.shell_type in _SHELLS:
                elements, etype = part.ids(part.shell), part.shell_type
                model.meshdomains_.add_shell_domain(feb.meshdomains.ShellDomain(name=name, mat=name, shell_thickness=params["shell_thickness_mm"]))
            elif part.solid is not None and part.solid_type in ("tet4", "tet10"):
                elements, etype = part.febio_solid(), part.solid_type
                model.meshdomains_.add_solid_domain(feb.meshdomains.SolidDomain(name=name, mat=name))
            else:
                got = part.shell_type or part.solid_type
                raise ValueError(f"{name}: a rigid bone must be a {'/'.join(sorted(_SHELLS))} shell or a tet4/tet10 solid, got {got}")
        else:
            if part.solid is None or part.solid_type is None:
                raise ValueError(f"{name}: expected a solid mesh (hex8, hex20, hex27, tet4 or tet10), got {part.shell_type} shells")
            elements, etype = part.febio_solid(), part.solid_type
            if params["materials"][name].get("fibers"):
                _check_circumferential_edge(part)
            model.material_.add_material(_material(name, params["material_model"], params["materials"][name]))
            model.meshdomains_.add_solid_domain(feb.meshdomains.SolidDomain(name=name, mat=name))
        model.mesh_.add_element_domain(feb.mesh.numpy_to_elements(elements, etype, name=name, offset=elem_offset))  # ty: ignore[invalid-argument-type]
        elem_offset += len(elements)
        mat_ids[name] = len(model.material_.all_materials)
        for set_name, local in part.node_sets.items():
            if local.size:
                model.mesh_.add_node_set(feb.mesh.NodeSet(name=f"{name}_{set_name}", text=",".join(map(str, part.ids(local)))))

    # Cartilage bone side -> rigid bone.
    for bone, spec in bones.items():
        for cartilage in spec.get("attached", []):
            model.boundary_.add_bc(feb.boundary.BCRigid(name=f"{cartilage}_to_{bone}", node_set=f"{cartilage}_bone_side", rb=str(mat_ids[bone])))

    # Meniscal horns -> one dummy rigid body per horn: the horn's nodes are attached
    # to it with a rigid BC, so the horn moves as a rigid piece. The body's center
    # (its rotation pivot) is the horn-node centroid; one small tri3 shell element
    # there defines the rigid material (no mechanical role).
    attach = params["horn_attachment"]
    next_node = offset
    dummies: list[str] = []
    for name, part in parts.items():
        if not name.endswith("meniscus"):
            continue
        for horn in attach["horns"]:
            body = f"{name}_{horn}_anchor"
            center = part.points[part.node_sets[horn]].mean(0)
            triangle = center + 0.5 * np.eye(3)
            model.mesh_.add_node_domain(feb.mesh.numpy_to_nodes(triangle, name=body, offset=next_node))
            tri_ids = np.arange(3) + 1 + next_node
            next_node += 3
            model.mesh_.add_element_domain(feb.mesh.numpy_to_elements(tri_ids, "tri3", name=body, offset=elem_offset))
            elem_offset += 1
            model.material_.add_material(feb.material.RigidBody(name=body, center_of_mass=",".join(f"{c:.6g}" for c in center)))
            mat_ids[body] = len(model.material_.all_materials)
            model.meshdomains_.add_shell_domain(feb.meshdomains.ShellDomain(name=body, mat=body, shell_thickness=params["shell_thickness_mm"]))
            model.boundary_.add_bc(feb.boundary.BCRigid(name=f"{name}_{horn}_to_{body}", node_set=f"{name}_{horn}", rb=str(mat_ids[body])))
            dummies.append(body)

    # Contact surfaces and sliding-elastic interfaces. `pairs` (optional) are defined in
    # the compress and load steps (off in distract); `global_pairs` once at model level,
    # active in every step. FEBio only writes contact pressure/gap to the plot file
    # for a step-level interface in the first step that defines it, so the load-step
    # copies of `pairs` are missing from the plot (reproducer: kc_repro). Without a
    # distract step, make every pair global.
    # Each interface gets its own copy of both surfaces, named <surface>@<other surface>
    # (e.g. femoral_cartilage_articular_side@medial_tibial_cartilage_articular_side):
    # FEBio writes a surface to the plot file once, with the contact pressure/gap of
    # only the first interface that uses it, so a surface shared by several interfaces
    # would hide the others' contact.
    contact = feb.contact.Contact()
    step_pairs = [tuple(pair) for pair in params["contact"].get("pairs", [])]
    global_pairs = [tuple(pair) for pair in params["contact"].get("global_pairs", [])]
    all_pairs = [*step_pairs, *global_pairs]
    if len(set(all_pairs)) != len(all_pairs):
        raise ValueError(f"contact: duplicate pairs in {all_pairs}")
    for primary, secondary in all_pairs:
        for surf, other in ((primary, secondary), (secondary, primary)):
            part_name, set_name = _split_surface_name(surf, parts)
            model.mesh_.add_surface(_surface(f"{surf}@{other}", parts[part_name], set_name))
        pair = f"{primary}--{secondary}"
        model.mesh_.add_surface_pair(feb.mesh.SurfacePair(name=pair, primary=f"{primary}@{secondary}", secondary=f"{secondary}@{primary}"))
        interface = feb.contact.SlidingElastic(name=pair, surface_pair=pair, **params["contact"]["settings"])
        (model.contact_ if (primary, secondary) in global_pairs else contact).add_contact(interface)

    # Overclosure of every contact pair on the mesh (along e3), by which side of the
    # joint each surface moves with: femur side (femur + attached cartilage), tibia
    # side, menisci. Always reported; it drives the optional distraction (step 1).
    dist, comp = params["distraction"], params["compression"]
    distract = bool(dist.get("enabled", True))
    menisci = [n for n in parts if n.endswith("meniscus")]
    side = {n: "femur" for n in ["femur", *bones["femur"].get("attached", [])]}
    side |= {n: "tibia" for n in ["tibia", *bones["tibia"].get("attached", [])]}
    side |= {m: "meniscus" for m in menisci}
    overclosure: dict[tuple[str, str], float] = {}
    for a, b in all_pairs:
        (pa, sa), (pb, sb) = _split_surface_name(a, parts), _split_surface_name(b, parts)
        if (side[pa], side[pb]) in (("tibia", "femur"), ("tibia", "meniscus"), ("meniscus", "femur")):
            (pa, sa), (pb, sb) = (pb, sb), (pa, sa)  # (upper, lower)
        overclosure[(a, b)] = _overclosure(parts[pa], sa, parts[pb], sb, up)
    worst = max(overclosure, key=lambda pair: overclosure[pair])
    print(f"overclosure on the mesh: max {overclosure[worst]:.3f} mm ({worst[0]} / {worst[1]})")
    lower_tibia = lift_femur = 0.0
    if distract:
        # Femur side is raised, tibia side lowered, menisci stay. A femur-side/tibia-side
        # pair needs the sum of both.
        clearance = float(dist["clearance_mm"])
        femoral_gap = tibial_gap = through_gap = 0.0
        for (a, b), gap in overclosure.items():
            (pa, _), (pb, _) = _split_surface_name(a, parts), _split_surface_name(b, parts)
            if (side[pa], side[pb]) in (("tibia", "femur"), ("tibia", "meniscus"), ("meniscus", "femur")):
                pa, pb = pb, pa  # (upper, lower)
            match side[pa], side[pb]:
                case "femur", "meniscus":
                    femoral_gap = max(femoral_gap, gap)
                case "meniscus", "tibia":
                    tibial_gap = max(tibial_gap, gap)
                case "femur", "tibia":
                    through_gap = max(through_gap, gap)
                case pair:
                    raise ValueError(f"contact pair {a} / {b}: no distraction rule for sides {pair}")
            if (a, b) in global_pairs and gap > float(params["contact"]["settings"]["gaptol"]):
                raise ValueError(f"global contact pair {a} / {b} overlaps by {gap:.3f} mm at the start; it would act during distraction")
        lower_tibia, lift_femur = tibial_gap + clearance, femoral_gap + clearance
        if (deficit := through_gap + clearance - lower_tibia - lift_femur) > 0:
            lower_tibia, lift_femur = lower_tibia + deficit / 2, lift_femur + deficit / 2
        print(
            f"distraction: femoral {femoral_gap:.3f}, tibial {tibial_gap:.3f}, femur-tibia {through_gap:.3f} mm "
            f"-> tibia lowered {lower_tibia:.3f}, femur raised {lift_femur:.3f} mm"
        )

    # Steps, each spanning 1.0 of analysis time.
    names = (["distract"] if distract else []) + ["compress", "load"]
    start_of = {name: float(i) for i, name in enumerate(names)}
    t_compress, t_load = start_of["compress"], start_of["load"]
    d, force = float(comp["displacement_mm"]), float(comp["force_N"])

    # Load curves (positions in mm along e3, absolute from the original pose).
    #   1: tibia: lowered by its overclosure during distraction, then held
    #   2: femur: raised by its overclosure during distraction, then driven to
    #      -displacement_mm relative to the tibia's held position by the end of
    #      compress (so relative to the original femur-tibia pose)
    #   3: load-step force scale 0 -> 1
    #   4: must points (plot output times) and dtmax for every step
    #   5: dummy horn bodies: held during distraction, then lowered with the tibia
    #      during compress (back to their original pose relative to it)
    curves = {
        1: [(0.0, 0.0), (t_compress, -lower_tibia)],
        2: [(0.0, 0.0), (t_compress, lift_femur), (t_load, -d - lower_tibia)],
        3: [(t_load, 0.0), (t_load + 1.0, 1.0)],
        5: [(t_compress, 0.0), (t_load, -lower_tibia)],
    }
    must = [
        (start_of[n] + (j + 1) / params["steps"][n]["time_steps"], 1.0 / params["steps"][n]["time_steps"])
        for n in names
        for j in range(params["steps"][n]["time_steps"])
    ]
    curves[4] = must
    for lc in sorted(curves):  # FEBio wants the ids in order
        # Without distraction t_compress is 0: drop the repeated time 0.
        pts = [pt for i, pt in enumerate(curves[lc]) if i == 0 or pt[0] > curves[lc][i - 1][0]]
        points = feb.loaddata.CurvePoints(points=[f"{t:.6g},{v:.6g}" for t, v in pts])
        if lc == 4:
            model.loaddata_.add_load_curve(feb.loaddata.LoadCurve(id=lc, interpolate="STEP", points=points))
        else:
            model.loaddata_.add_load_curve(feb.loaddata.LoadCurve(id=lc, points=points))

    # Tibia: rotations fixed, translation prescribed along e3 (curve 1).
    tib, fem = str(mat_ids["tibia"]), str(mat_ids["femur"])
    model.rigid_.add_rigid_bc(feb.rigid.RigidFixed(rb=tib, Ru_dof=1, Rv_dof=1, Rw_dof=1))
    for dof, component in zip(("x", "y", "z"), up, strict=True):
        model.rigid_.add_rigid_bc(feb.rigid.RigidPrescribed(rb=tib, dof=dof, value=feb.rigid.Value(lc=1, text=float(component))))

    # Dummy horn bodies: rotations free (pin); translation prescribed along e3
    # (curve 5), so fixed except while compress lowers them with the tibia.
    for body in dummies:
        for dof, component in zip(("x", "y", "z"), up, strict=True):
            model.rigid_.add_rigid_bc(feb.rigid.RigidPrescribed(rb=str(mat_ids[body]), dof=dof, value=feb.rigid.Value(lc=5, text=float(component))))

    # Femur along e3 with ordinary rigid-body BCs/loads (global x/y/z dofs), so e3
    # must lie along one image axis for a displacement that constrains e3 alone.
    axis = int(np.argmax(np.abs(e3)))
    if np.abs(np.delete(e3, axis)).max() > 1e-6:
        raise ValueError(f"grood_suntay.e3 {e3.tolist()} must lie along an image axis to prescribe the femur along it alone")
    femur_dof: Literal["x", "y", "z"] = ("x", "y", "z")[axis]
    femur_sign = float(np.sign(e3[axis]))

    # Grood & Suntay joints for the other five femur DoFs (rotations, AP along e2,
    # ML along e1), held at 0 in the steps listed in `grood_suntay.connectors_in`;
    # elsewhere the femur is free in those DoFs and the (then unconnected) ghost
    # bodies are fixed. The e3 joint holds internal-external rotation only.
    # With hold_with: rigid_bc those DoFs are instead fixed by plain rigid-body BCs in
    # every step (exact; equivalent because e3 lies along an image axis and e1, e2 are
    # perpendicular to it), and no ghost bodies or joints are built.
    hold_with = gs.get("hold_with", "joints")
    if hold_with not in ("joints", "rigid_bc"):
        raise ValueError(f"grood_suntay.hold_with must be 'joints' or 'rigid_bc', got {hold_with!r}")
    femur_origin, tibia_origin = np.asarray(gs["femur_origin"], dtype=float), np.asarray(gs["tibia_origin"], dtype=float)
    floating = (femur_origin + tibia_origin) / 2
    ghosts = ("femurGhost", "tibiaGhost") if hold_with == "joints" else ()
    for ghost in ghosts:
        model.add_simple_rigid_body(origin=(float(floating[0]), float(floating[1]), float(floating[2])), name=ghost)
        mat_ids[ghost] = len(model.material_.all_materials)
    # rigid_bc: femur translations along `free_translations` (subset of e1, e2) are
    # released in the steps listed in `free_in`; held translations must map onto
    # image axes (both e1 and e2 held/free always does, since e3 is an image axis).
    free = set(gs.get("free_translations", []))
    if free - {"e1", "e2"}:
        raise ValueError(f"grood_suntay.free_translations must be a subset of [e1, e2], got {sorted(free)}")
    free_in = set(gs.get("free_in", []))
    if free and free_in - set(names):
        raise ValueError(f"grood_suntay.free_in names unknown steps {sorted(free_in - set(names))}; steps are {names}")
    if "distract" in free_in and free:
        raise ValueError("grood_suntay.free_in: the femur cannot be free in 'distract' (no contact there)")
    other_axes = [a for a in range(3) if a != axis]

    def held_axes(step: str) -> set[int]:
        held = [d for k, d in (("e1", e1), ("e2", e2)) if not (k in free and step in free_in)]
        if len(held) == 2:
            return set(other_axes)
        if not held:
            return set()
        (direction,) = held
        a = int(np.argmax(np.abs(direction)))
        if np.abs(np.delete(direction, a)).max() > 1e-6:
            raise ValueError(f"holding only {direction.tolist()} needs it along an image axis (use joints, or free both e1 and e2)")
        return {a}

    def hold_femur(step: str) -> feb.rigid.RigidFixed:
        held = held_axes(step)
        return feb.rigid.RigidFixed(
            rb=fem, Rx_dof=1 if 0 in held else 0, Ry_dof=1 if 1 in held else 0, Rz_dof=1 if 2 in held else 0, Ru_dof=1, Rv_dof=1, Rw_dof=1
        )

    # prescribed_motion: {femur: {time: [...], x: [...], y: [...]}}, displacements from
    # the original pose (mm, image axes), for axes released above.
    motion = params.get("prescribed_motion") or {}
    if unknown_bodies := set(motion) - {"femur"}:
        raise ValueError(f"prescribed_motion: only the femur has released translations, got {sorted(unknown_bodies)}")
    path = motion.get("femur", {})
    released = {("x", "y", "z")[a] for n in names for a in other_axes if a not in held_axes(n)} if hold_with == "rigid_bc" else set()
    if not_free := set(path) - {"time"} - released:
        raise ValueError(f"prescribed_motion: femur axes {sorted(not_free)} are not released (released: {sorted(released)})")
    replayed: dict[Literal["x", "y", "z"], int] = {}  # axis -> load curve
    for a in ("x", "y", "z"):
        if a in path:
            replayed[a] = max(curves) + 1 + len(replayed)
            points = feb.loaddata.CurvePoints(points=[f"{t:.6g},{v:.6g}" for t, v in zip(path["time"], path[a], strict=True)])
            model.loaddata_.add_load_curve(feb.loaddata.LoadCurve(id=replayed[a], points=points))

    tol = gs["connector"]

    def joint(name: str, a: str, b: str, origin: NDArray[np.float64], axis: NDArray[np.float64], **dofs: Any) -> feb.rigid.RigidCylindricalJoint:
        return feb.rigid.RigidCylindricalJoint(
            name=name,
            body_a=str(mat_ids[a]),
            body_b=str(mat_ids[b]),
            joint_origin=_vec(origin),
            joint_axis=_vec(axis),
            laugon=tol["laugon"],
            auto_penalty=1,
            tolerance=0,
            gaptol=tol["gaptol"],
            angtol=tol["angtol"],
            prescribed_rotation=1,
            rotation=feb.rigid.Value(text=0.0),
            **dofs,
        )

    held = {"prescribed_translation": 1, "translation": feb.rigid.Value(text=0.0)}
    connectors_in = set(gs["connectors_in"]) if hold_with == "joints" else set()
    unknown = connectors_in - {"distract", "compress", "load"}
    if unknown:
        raise ValueError(f"grood_suntay.connectors_in names unknown steps {sorted(unknown)}; steps are {names}")
    connectors_in &= set(names)  # a skipped distract step may still be listed

    def step_rigid(name: str) -> feb.rigid.Rigid:
        rigid = feb.rigid.Rigid()
        if name == "load":
            for dof, component in zip(("Rx", "Ry", "Rz"), e3, strict=True):
                if abs(component) > 1e-12:
                    rigid.add_rigid_load(feb.rigid.RigidForceLoad(rb=fem, dof=dof, value=feb.rigid.Value(lc=3, text=-force * float(component))))
        else:
            rigid.add_rigid_bc(feb.rigid.RigidPrescribed(rb=fem, dof=femur_dof, value=feb.rigid.Value(lc=2, text=femur_sign)))
        if hold_with == "rigid_bc":
            rigid.add_rigid_bc(hold_femur(name))
            for dof, lc in replayed.items():
                if "xyz".index(dof) not in held_axes(name):
                    rigid.add_rigid_bc(feb.rigid.RigidPrescribed(rb=fem, dof=dof, value=feb.rigid.Value(lc=lc, text=1.0)))
        elif name in connectors_in:
            rigid.add_rigid_connector(joint("E1_flexion_ML", "femurGhost", "femur", femur_origin, e1, **held))
            rigid.add_rigid_connector(joint("E2_varus_valgus_AP", "tibiaGhost", "femurGhost", floating, e2, **held))
            rigid.add_rigid_connector(joint("E3_internal_external", "tibia", "tibiaGhost", tibia_origin, e3, prescribed_translation=0))
        else:
            for ghost in ghosts:
                rigid.add_rigid_bc(feb.rigid.RigidFixed(rb=str(mat_ids[ghost]), Rx_dof=1, Ry_dof=1, Rz_dof=1, Ru_dof=1, Rv_dof=1, Rw_dof=1))
        return rigid

    model.control_ = None  # each step carries its own Control
    for i, name in enumerate(names):
        n = params["steps"][name]["time_steps"]
        plot_level = params["steps"][name].get("plot_level", params["solver"]["plot_level"])
        model.step_.add_step(
            feb.step.StepEntry(
                id=i + 1,
                name=name,
                control=_control(n, 1.0 / n, params["solver"], plot_level),
                contact=None if name == "distract" or not step_pairs else contact,
                rigid=step_rigid(name),
            )
        )

    model.output_.add_plotfile(feb.output.OutputPlotfile(all_vars=[feb.output.Var(type=v) for v in params["plot_variables"]]))
    # Rigid body reaction forces and positions (femur, tibia), written into run.log.
    model.output_.add_logfile(feb.output.OutputLogfile(rigid_body_data=[feb.output.DataEntry(data="Fx;Fy;Fz;x;y;z", text=f"{fem},{tib}")]))
    return model


def _split_surface_name(surface: str, parts: dict[str, Part]) -> tuple[str, str]:
    """`medial_meniscus_superior` -> ("medial_meniscus", "superior")."""
    for name in sorted(parts, key=len, reverse=True):
        if surface.startswith(f"{name}_") and (set_name := surface[len(name) + 1 :]) in parts[name].face_sets:
            return name, set_name
    raise ValueError(f"contact surface {surface!r} is not <structure>_<face set>; sets: " + str({n: sorted(p.face_sets) for n, p in parts.items()}))
