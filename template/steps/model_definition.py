"""STUDY-SPECIFIC: tibiofemoral contact of a knee with menisci and ligaments (pyfebio model).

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
    dummy rigid body, centred at the horn-node centroid. Dummy bodies are fixed in
    space with their rotations free (a pin at the centroid); the tibia is fixed too.
  * Ligaments (`ligaments`): bundles of tension-only nonlinear springs from femur to
    tibia, quadratic toe region up to strain lambda0 - 1, then linear; force scale
    E * area. `prestretch` is the stretch of the bundle in the imaged pose (< 1: slack).
    Their stiffness ramps up from 0 over the first phase, so they do not pull at t = 0.
  * Contact: sliding-elastic, one interface per configured pair (primary first):
    menisci (primary) against the femoral and tibial cartilage and against the
    femur and tibia bone surfaces; femoral cartilage (primary) against each tibial
    cartilage. kneemesh gives one meniscus `body` set; it is split here into
    superior/inferior by the face normal relative to e3. A bone's `surface` is its
    whole shell, or the boundary of its solid mesh, wound outward. Each interface has
    its own copies of its two surfaces, <surface>@<other surface> (also the names in
    the plot file's surface data). Each pair's overclosure on the mesh is printed at
    build time (kneemesh's overclosure removal should leave none).
  * Joint (`joint`): the femur moves relative to the fixed tibia in the Grood & Suntay
    joint coordinate system, in one analysis step divided into phases
    (`biomech_sim_core.grood_suntay`, ADR-0020): each phase gives rotations and
    translations to reach, or moments and forces on the free ones, and the stiffness
    of the soft springs that hold a free joint until contact and ligaments do. The
    femur's and tibia's centres of mass are the joint origins. Each phase has
    `time_steps` evenly spaced must points (dtmax and, with PLOT_MUST_POINTS, the
    plot output times). `prescribed_motion` (set by the mesh-convergence workflow,
    not the config) prescribes the femur's translations along a recorded path (image
    axes), so every mesh is compared in the same settled pose.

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
from typing import Any

import meshio
import numpy as np
import pyfebio as feb
from numpy.typing import NDArray
from scipy.spatial import KDTree

from biomech_sim_core.grood_suntay import POSE_DATA, Axis, JointFrame, JointSettings, Phase, add_joint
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
    """Static step with line search; dtmax follows the must-point curve (load curve 1).
    `solver`: qn_method (full-Newton | Broyden | BFGS), max_refs (stiffness
    reformations per time step), max_retries, opt_iter (iterations per time step the
    time stepper aims for), symmetric_stiffness."""
    method = solver["qn_method"]
    if method not in _QN_METHODS:
        raise ValueError(f"solver.qn_method must be one of {sorted(_QN_METHODS)}, got {method!r}")
    return feb.control.Control(
        time_steps=time_steps,
        step_size=step_size,
        plot_level=plot_level,  # ty: ignore[invalid-argument-type]  # validated by pyfebio
        solver=feb.control.SolidSolver(
            qn_method=_QN_METHODS[method](),
            lsiter=10,
            max_refs=int(solver["max_refs"]),
            symmetric_stiffness=solver.get("symmetric_stiffness", "non-symmetric"),
        ),
        time_stepper=feb.control.TimeStepper(
            dtmax=feb.control.TimeStepValue(lc=1), max_retries=int(solver["max_retries"]), opt_iter=int(solver.get("opt_iter", 11))
        ),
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

    joint = params["joint"]
    frame = JointFrame(*(np.asarray(joint[k], dtype=float) for k in ("femur_origin", "tibia_origin", "e1", "e3")))
    up = frame.e3  # superior: compression is along -e3
    femur_c, tibia_c = (parts[b].points.mean(0) for b in ("femur", "tibia"))
    if (femur_c - tibia_c) @ up <= 0:
        raise ValueError(f"joint.e3 {up.tolist()} does not point from the tibia toward the femur")
    origins = {"femur": frame.femur_origin, "tibia": frame.tibia_origin}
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
            # Centre of mass: the joint origin (femur, tibia), where loads act and poses are logged.
            center = origins.get(name, part.points.mean(0))
            model.material_.add_material(feb.material.RigidBody(name=name, center_of_mass=",".join(f"{c:.10g}" for c in center)))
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

    # Contact surfaces and sliding-elastic interfaces, at model level (one analysis step).
    # Each interface gets its own copy of both surfaces, named <surface>@<other surface>
    # (e.g. femoral_cartilage_articular_side@medial_tibial_cartilage_articular_side):
    # FEBio writes a surface to the plot file once, with the contact pressure/gap of
    # only the first interface that uses it, so a surface shared by several interfaces
    # would hide the others' contact.
    pairs = [tuple(pair) for pair in params["contact"]["pairs"]]
    if len(set(pairs)) != len(pairs):
        raise ValueError(f"contact: duplicate pairs in {pairs}")
    for primary, secondary in pairs:
        for surf, other in ((primary, secondary), (secondary, primary)):
            part_name, set_name = _split_surface_name(surf, parts)
            model.mesh_.add_surface(_surface(f"{surf}@{other}", parts[part_name], set_name))
        pair = f"{primary}--{secondary}"
        model.mesh_.add_surface_pair(feb.mesh.SurfacePair(name=pair, primary=f"{primary}@{secondary}", secondary=f"{secondary}@{primary}"))
        model.contact_.add_contact(feb.contact.SlidingElastic(name=pair, surface_pair=pair, **params["contact"]["settings"]))

    # Overclosure of every contact pair on the mesh (along e3), upper surface against
    # lower by which side of the joint each moves with: femur side (femur + attached
    # cartilage), menisci, tibia side.
    rank = {n: 0 for n in ["femur", *bones["femur"].get("attached", [])]}
    rank |= {n: 1 for n in parts if n.endswith("meniscus")}
    rank |= {n: 2 for n in ["tibia", *bones["tibia"].get("attached", [])]}
    overclosure: dict[tuple[str, str], float] = {}
    for a, b in pairs:
        upper, lower = sorted((_split_surface_name(a, parts), _split_surface_name(b, parts)), key=lambda s: rank[s[0]])
        overclosure[(a, b)] = _overclosure(parts[upper[0]], upper[1], parts[lower[0]], lower[1], up)
    worst = max(overclosure, key=lambda pair: overclosure[pair])
    print(f"overclosure on the mesh: max {overclosure[worst]:.3f} mm ({worst[0]} / {worst[1]})")

    # Dummy horn bodies: fixed in space, rotations free (a pin at the horn centroid).
    for body in dummies:
        model.rigid_.add_rigid_bc(feb.rigid.RigidFixed(rb=str(mat_ids[body]), Rx_dof=1, Ry_dof=1, Rz_dof=1))

    # The phases of the one analysis step, and their must points (load curve 1: dtmax).
    specs = [dict(spec) for spec in joint["phases"]]
    time_steps = [int(spec.pop("time_steps")) for spec in specs]
    phases = [Phase.model_validate(spec) for spec in specs]
    must: list[tuple[float, float]] = []
    start = 0.0
    for phase, n in zip(phases, time_steps, strict=True):
        must += [(start + (j + 1) * phase.duration / n, phase.duration / n) for j in range(n)]
        start += phase.duration
    # Full precision: FEBio snaps a step to a must point only within 1e-12 of the analysis
    # time; at 8 digits, gaps of 1/90 rounded longer than dtmax left steps ~1e-7 short of
    # the must point and an unsolvable sliver step after them (2026-12-10).
    points = feb.loaddata.CurvePoints(points=[f"{t:.17g},{dt:.17g}" for t, dt in must])
    model.loaddata_.add_load_curve(feb.loaddata.LoadCurve(id=1, interpolate="STEP", points=points))

    plan = add_joint(
        model,
        frame,
        phases,
        settings=JointSettings.model_validate(joint.get("settings", {})),
        translation_paths=_replayed(params.get("prescribed_motion") or {}, frame),
    )
    for note in plan.approximations:
        print(f"joint: {note}")
    _add_ligaments(model, params.get("ligaments") or {}, mat_ids, ramp_until=phases[0].duration)

    model.control_ = _control(len(must), plan.duration / len(must), params["solver"], params["solver"]["plot_level"])
    model.output_.add_plotfile(feb.output.OutputPlotfile(all_vars=[feb.output.Var(type=v) for v in params["plot_variables"]]))
    # Femur and tibia poses (`grood_suntay.read_poses`) and rigid reaction forces, in run.log.
    fem, tib = mat_ids["femur"], mat_ids["tibia"]
    model.output_.add_logfile(feb.output.OutputLogfile(rigid_body_data=[feb.output.DataEntry(data=f"{POSE_DATA};Fx;Fy;Fz", text=f"{fem},{tib}")]))
    return model


def _replayed(motion: dict[str, Any], frame: JointFrame) -> dict[Axis, tuple[list[float], NDArray[np.float64]]]:
    """`prescribed_motion` {femur: {time: [...], x: [...], ...}}: displacements from the
    imaged pose along image axes, as paths of the joint's translations along e1 and e2.
    The tibia is fixed and the rotations must be held, so they are the same motion."""
    if not motion:
        return {}
    if unknown := set(motion) - {"femur"}:
        raise ValueError(f"prescribed_motion: only the femur can follow a path, got {sorted(unknown)}")
    path = motion["femur"]
    given = [a for a in "xyz" if a in path]
    u = np.zeros((len(path["time"]), 3))
    for a in given:
        u[:, "xyz".index(a)] = path[a]
    out: dict[Axis, tuple[list[float], NDArray[np.float64]]] = {}
    for axis, e in (("e1", frame.axes[0]), ("e2", frame.axes[1])):
        if np.abs(np.delete(e, ["xyz".index(a) for a in given])).max() > 1e-6:
            raise ValueError(f"prescribed_motion: {axis} {e.tolist()} has components along image axes that are not given ({given})")
        out[axis] = (list(path["time"]), u @ e)
    return out


def _add_ligaments(model: feb.model.Model, ligaments: dict[str, dict[str, Any]], mat_ids: dict[str, int], ramp_until: float) -> None:
    """One discrete set of springs (fibres) per ligament, proximal ends on the femur and
    distal ends on the tibia; their stiffness ramps from 0 to full by `ramp_until`."""
    if not ligaments:
        return
    ramp = max(c.id for c in model.loaddata_.load_controllers) + 1
    model.loaddata_.add_load_curve(feb.loaddata.LoadCurve(id=ramp, points=feb.loaddata.CurvePoints(points=["0,0", f"{ramp_until:.17g},1"])))
    node = max(n.id for domain in model.mesh_.nodes for n in domain.all_nodes) + 1
    first_material = len(model.discrete_.discrete_materials) + 1
    for i, (name, lig) in enumerate(ligaments.items()):
        if len(lig["proximal"]) != len(lig["distal"]):
            raise ValueError(f"ligament {name}: as many proximal as distal points (one per fibre)")
        ends: list[list[int]] = []
        for end, bone in (("proximal", "femur"), ("distal", "tibia")):
            nodes = feb.mesh.Nodes(name=f"{name}_{end}")
            ids = []
            for x in lig[end]:
                nodes.add_node(feb.mesh.Node(id=node, text=_vec(np.asarray(x, dtype=float))))
                ids.append(node)
                node += 1
            model.mesh_.add_node_domain(nodes)
            model.boundary_.add_bc(feb.boundary.BCRigid(name=f"{name}_{end}_to_{bone}", node_set=f"{name}_{end}", rb=str(mat_ids[bone])))
            ends.append(ids)
        fibres = feb.mesh.DiscreteSet(name=name)
        for a, b in zip(*ends, strict=True):
            fibres.add_element(new_element=feb.mesh.DiscreteElement(text=f"{a},{b}"))
        model.mesh_.add_discrete_set(fibres)
        # Strain x from the imaged length; slack (or pre-strain) p = prestretch - 1; toe up
        # to strain e0 = lambda0 - 1, then linear with slope 1 (times the scale E * area).
        p, e0 = float(lig["prestretch"]) - 1, float(lig["lambda0"]) - 1
        law = f"H(x + {p:.6g}) * ({0.5 / e0:.6g} * (x + {p:.6g}) ^ 2) * (1.0 - H(x + {p - e0:.6g})) + H(x + {p - e0:.6g}) * (x + {p - e0 / 2:.6g})"
        scale = feb.rigid.Value(lc=ramp, text=float(lig["youngs_modulus"]) * float(lig["area"]))
        model.discrete_.add_discrete_material(
            feb.discrete.NonlinearSpring(
                id=first_material + i, name=name, measure="strain", scale=scale, force=feb.discrete.NonlinearSpringForce(math=law)
            )
        )
        model.discrete_.add_discrete_element(feb.discrete.DiscreteEntry(dmat=first_material + i, discrete_set=name))


def _split_surface_name(surface: str, parts: dict[str, Part]) -> tuple[str, str]:
    """`medial_meniscus_superior` -> ("medial_meniscus", "superior")."""
    for name in sorted(parts, key=len, reverse=True):
        if surface.startswith(f"{name}_") and (set_name := surface[len(name) + 1 :]) in parts[name].face_sets:
            return name, set_name
    raise ValueError(f"contact surface {surface!r} is not <structure>_<face set>; sets: " + str({n: sorted(p.face_sets) for n, p in parts.items()}))
