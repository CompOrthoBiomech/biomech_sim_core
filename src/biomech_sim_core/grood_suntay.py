"""Knee motion and loads in the Grood & Suntay convention, in one FEBio analysis step.

Convention (Grood & Suntay 1983), for the femur relative to the tibia:

  e1  femur-fixed axis (flexion-extension; medial-lateral)
  e3  tibia-fixed axis (internal-external rotation; compression-distraction)
  e2  floating axis, e3 x e1 (varus-valgus; anterior-posterior)

* Rotations (degrees) are right-handed about e1, e2, e3, in the joint's order: the femur
  turns about its own e1, then about e2, then about the tibia's e3. All are 0 in the
  imaged pose, where e1, e2, e3 must be orthonormal.
* Translations are the changes of H . e_i from the imaged pose; H goes from the tibial
  origin to the femoral origin (G&S's clinical translations).
* Forces act on the femur at its origin, along the current e_i. Moments are couples on it,
  about the current e_i, so a force adds no moment about the femoral origin. The tibia
  takes the opposite.

The tibia is fixed in space. A chain of three cylindrical joints (tibia -e3- ghost -e2-
ghost -e1- femur) holds the prescribed rotations and translations; what is not given is
free. Everything happens in one analysis step, because FEBio's joints do not carry their
values from one step to the next. The step is divided into phases (`Phase`), and a degree of
freedom is either prescribed or free in all of them.

Soft springs between the bones keep a free joint in place until contact and ligaments
hold it. They can fade out (`Phase.spring`), so that they do not bias the result.

How FEBio (4.13) has to be used for this, from its source and tests (ADR-0020):

* PENALTY joints with a high fixed stiffness. LAGMULT ignores every prescribed value and
  load; AUGLAG's stored force does not turn with the joint's axis.
* Forces go to the femur directly, not through the joints: a joint's force acts at two
  points that slide apart along its axis, which adds a false moment.
* Solve with non-symmetric stiffness. FEBio 4.13 has two errors in its stiffness matrix
  that slow full Newton down, or stop it, when the knee is free to rotate and flexes.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Literal, Self

import numpy as np
import pyfebio as feb
from numpy.typing import ArrayLike, NDArray
from pydantic import Field, model_validator

from .models.common import BioSimModel

Axis = Literal["e1", "e2", "e3"]
AXES: tuple[Axis, ...] = ("e1", "e2", "e3")
_FORCES: tuple[Literal["Rx", "Ry", "Rz"], ...] = ("Rx", "Ry", "Rz")
Array = NDArray[np.float64]

#: What FEBio must log (`rigid_body_data`, femur and tibia) for `read_poses`.
POSE_DATA = "x;y;z;thx;thy;thz"


class Phase(BioSimModel):
    """A part of the analysis step. Values are those at its end, reached linearly from the
    previous phase's (0 at the start)."""

    name: str
    duration: float = Field(default=1.0, gt=0)
    #: From the imaged pose; "hold" keeps the previous phase's value.
    rotation: dict[Axis, float | Literal["hold"]] = Field(default_factory=dict)  # degrees
    translation: dict[Axis, float | Literal["hold"]] = Field(default_factory=dict)
    #: On free degrees of freedom; 0 if not given, also if the previous phase had a load.
    moment: dict[Axis, float] = Field(default_factory=dict)
    force: dict[Axis, float] = Field(default_factory=dict)
    #: Stiffness of each soft spring at the end of the phase (logarithmic in between; the
    #: first phase's is constant). None: the previous phase's.
    spring: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _motion_or_load(self) -> Self:
        for motion, load, what in ((self.rotation, self.moment, "moment"), (self.translation, self.force, "force")):
            if both := sorted(set(motion) & set(load)):
                raise ValueError(f"phase {self.name!r}: {', '.join(both)} has both a motion and a {what}; a load needs a free degree of freedom")
        return self


class JointSettings(BioSimModel):
    """Numerical parameters (N, mm, rad)."""

    #: Rotations are off by moment / moment_penalty, translations by force / force_penalty.
    force_penalty: float = Field(default=1e5, gt=0)
    moment_penalty: float = Field(default=1e9, gt=0)
    #: The soft springs are on the flexion axis, this far to each side of the femoral origin,
    #: so they do not resist flexion.
    spring_arm: float = Field(default=40.0, gt=0)
    spring: float = Field(default=0.01, gt=0)  # stiffness, if no phase gives one
    samples: int = Field(default=50, ge=2)  # points per phase, for curves that are not linear


def _rot(axis: int, angle: float) -> Array:
    c, s = math.cos(angle), math.sin(angle)
    i, j = (axis + 1) % 3, (axis + 2) % 3
    r = np.eye(3)
    r[i, i] = r[j, j] = c
    r[i, j], r[j, i] = -s, s
    return r


def from_rotation_vector(v: ArrayLike) -> Array:
    """The rotation matrix of FEBio's `thx;thy;thz`."""
    v = np.asarray(v, dtype=float)
    angle = float(np.linalg.norm(v))
    if angle < 1e-14:
        return np.eye(3)
    x, y, z = v / angle
    k = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    return np.eye(3) + math.sin(angle) * k + (1 - math.cos(angle)) * (k @ k)


@dataclass(frozen=True)
class JointCoordinates:
    rotation: Array  # degrees about e1, e2, e3
    translation: Array  # along e1, e2, e3, from the imaged pose
    axes: Array  # rows: the current e1, e2, e3


@dataclass(frozen=True)
class JointFrame:
    """The joint in the imaged pose. e1 and e3 must be perpendicular; e2 is e3 x e1."""

    femur_origin: Array
    tibia_origin: Array
    e1: Array
    e3: Array

    def __post_init__(self) -> None:
        for name in ("femur_origin", "tibia_origin", "e1", "e3"):
            object.__setattr__(self, name, np.asarray(getattr(self, name), dtype=float).reshape(3))
        for name in ("e1", "e3"):
            v = getattr(self, name)
            if (n := float(np.linalg.norm(v))) < 1e-12:
                raise ValueError(f"{name} has no length")
            object.__setattr__(self, name, v / n)
        if abs(float(self.e1 @ self.e3)) > 1e-6:
            raise ValueError(f"e1 and e3 must be perpendicular in the imaged pose, e1 . e3 = {float(self.e1 @ self.e3):.2g}")

    @property
    def axes(self) -> Array:
        """Rows: e1, e2, e3."""
        return np.array([self.e1, np.cross(self.e3, self.e1), self.e3])

    def coordinates(self, femur: ArrayLike, femur_rotation: ArrayLike, tibia: ArrayLike, tibia_rotation: ArrayLike) -> JointCoordinates:
        """The joint coordinates of a pose: positions of the two origins (centers of mass)
        and rotation matrices from the imaged pose, in this frame's coordinates."""
        rf, rt = np.asarray(femur_rotation, dtype=float), np.asarray(tibia_rotation, dtype=float)
        e1, e3 = rf @ self.e1, rt @ self.e3
        e2 = np.cross(e3, e1)
        if (n := float(np.linalg.norm(e2))) < 1e-9:
            raise ValueError("e1 and e3 are parallel: the joint coordinates are not defined")
        e2 /= n
        rel = self.axes @ rt.T @ rf @ self.axes.T  # = Rz(c) Ry(b) Rx(a)
        a, c = math.atan2(rel[2, 1], rel[2, 2]), math.atan2(rel[1, 0], rel[0, 0])
        b = math.atan2(-rel[2, 0], math.hypot(rel[2, 1], rel[2, 2]))
        axes = np.array([e1, e2, e3])
        h = np.asarray(femur, dtype=float) - np.asarray(tibia, dtype=float)
        h0 = self.axes @ (self.femur_origin - self.tibia_origin)
        return JointCoordinates(np.degrees([a, b, c]), axes @ h - h0, axes)


Path1D = Callable[[float], float]


@dataclass(frozen=True)
class _History:
    """A value over the phases, linear in between."""

    time: Array
    values: Array

    def __call__(self, t: float) -> float:
        return float(np.interp(t, self.time, self.values))

    @property
    def zero(self) -> bool:
        return not self.values.any()


def _motions(phases: Sequence[Phase], kind: Literal["rotation", "translation"], time: Array) -> dict[Axis, _History]:
    """The prescribed degrees of freedom, as given (degrees, length)."""
    out: dict[Axis, _History] = {}
    for axis in AXES:
        given = [axis in getattr(p, kind) for p in phases]
        if not any(given):
            continue
        if not all(given):
            missing = phases[given.index(False)].name
            raise ValueError(
                f"{kind} {axis} is prescribed in some phases but not in {missing!r}: within one analysis step a degree of freedom is prescribed "
                'throughout ("hold" keeps its value) or free throughout'
            )
        values = [0.0]
        for p in phases:
            v = getattr(p, kind)[axis]
            values.append(values[-1] if v == "hold" else float(v))
        out[axis] = _History(time, np.array(values))
    return out


def _loads(phases: Sequence[Phase], kind: Literal["moment", "force"], time: Array) -> dict[Axis, _History]:
    out = {axis: _History(time, np.array([0.0, *(getattr(p, kind).get(axis, 0.0) for p in phases)])) for axis in AXES}
    return {axis: h for axis, h in out.items() if not h.zero}


def _vec(v: ArrayLike) -> str:
    return ",".join(f"{c:.12g}" for c in np.asarray(v, dtype=float))


@dataclass(frozen=True)
class JointPlan:
    """What `add_joint` put into the model."""

    duration: float  # of the analysis step
    #: What is not exactly as given, in words. Empty: exact up to the penalties and springs.
    approximations: tuple[str, ...]


def add_joint(
    model: feb.model.Model,
    frame: JointFrame,
    phases: Sequence[Phase],
    *,
    femur: str = "femur",
    tibia: str = "tibia",
    settings: JointSettings | None = None,
    translation_paths: Mapping[Axis, tuple[ArrayLike, ArrayLike]] | None = None,
) -> JointPlan:
    """Add the joint to `model` (which must have its meshes): two ghost bodies, rigid
    conditions, loads, and load curves after the existing ones. They are at model level, for
    a model with one analysis step of `JointPlan.duration`.

    `femur` and `tibia` are rigid materials. Their `center_of_mass` must be the two origins:
    forces act at the femur's, and FEBio logs both for `read_poses`. Nothing else may constrain or load these two bodies' rigid degrees of freedom.

    `translation_paths` prescribes translations along a recorded path, (times, values),
    linear in between, instead of by the phases (which then must not give them), e.g. to
    hold another mesh on the path a free solve took."""
    cfg = settings or JointSettings()
    if not phases:
        raise ValueError("no phases")
    if len({p.name for p in phases}) != len(phases):
        raise ValueError("phase names must be unique")
    assert model.rigid_ is not None and model.loaddata_ is not None and model.material_ is not None
    bodies = {m.name: m for m in model.material_.all_materials if isinstance(m, feb.material.RigidBody)}
    if unknown := {femur, tibia} - set(bodies):
        raise ValueError(f"no rigid material {sorted(unknown)}; there are {sorted(str(b) for b in bodies)}")
    for body, origin in ((femur, frame.femur_origin), (tibia, frame.tibia_origin)):
        center = np.array([float(c) for c in str(bodies[body].center_of_mass).split(",")])
        if not np.allclose(center, origin, atol=1e-4):
            raise ValueError(f"{body}: center_of_mass {center.tolist()} must be its joint origin {origin.tolist()}")

    time = np.array([0.0, *np.cumsum([p.duration for p in phases])])
    rotation, translation = _motions(phases, "rotation", time), _motions(phases, "translation", time)
    moment, force = _loads(phases, "moment", time), _loads(phases, "force", time)
    path_times: list[Array] = []
    for axis, (t, values) in (translation_paths or {}).items():
        t, values = np.asarray(t, dtype=float).ravel(), np.asarray(values, dtype=float).ravel()
        if axis in translation or axis in force:
            raise ValueError(f"translation {axis} has a path, so the phases must not give it or a force along it")
        if len(t) != len(values) or len(t) < 2 or np.any(np.diff(t) <= 0):
            raise ValueError(f"the path of translation {axis} needs at least two points at increasing times")
        translation[axis] = _History(t, values)
        path_times.append(t[(t > 0) & (t < time[-1])])
    rigid, loaddata = model.rigid_, model.loaddata_
    next_id = max((c.id for c in loaddata.load_controllers), default=0) + 1

    def curve(f: Path1D, linear: bool) -> feb.rigid.Value:
        """A parameter that follows f."""
        nonlocal next_id
        t = time if linear else np.unique(np.concatenate([*(np.linspace(a, b, cfg.samples + 1) for a, b in pairwise(time)), *path_times]))
        points = feb.loaddata.CurvePoints(points=[f"{x:.12g},{f(float(x)):.12g}" for x in t])
        loaddata.add_load_curve(feb.loaddata.LoadCurve(id=next_id, points=points))
        next_id += 1
        return feb.rigid.Value(lc=next_id - 1, text=1.0)

    slides, notes = _slides(frame, rotation, translation)
    ghosts = (f"{tibia}_ghost", f"{femur}_ghost")
    for ghost in ghosts:
        x, y, z = (float(c) for c in frame.femur_origin)
        model.add_simple_rigid_body(origin=(x, y, z), name=ghost)
    rigid.add_rigid_bc(feb.rigid.RigidFixed(rb=tibia, Rx_dof=1, Ry_dof=1, Rz_dof=1, Ru_dof=1, Rv_dof=1, Rw_dof=1))

    # FEBio turns and moves body b relative to body a, but applies loads to body a.
    e1, e2, e3 = frame.axes
    chain: tuple[tuple[Axis, str, str, Array, Array, Array], ...] = (
        ("e3", tibia, ghosts[0], frame.tibia_origin, e3, e1),
        ("e2", ghosts[0], ghosts[1], frame.femur_origin, e2, e3),
        ("e1", ghosts[1], femur, frame.femur_origin, e1, e2),
    )
    for axis, a, b, origin, direction, transverse in chain:
        joint = feb.rigid.RigidCylindricalJoint(
            name=f"joint_{axis}",
            laugon="PENALTY",
            body_a=a,
            body_b=b,
            joint_origin=_vec(origin),
            joint_axis=_vec(direction),
            transverse_axis=_vec(transverse),
            force_penalty=cfg.force_penalty,
            moment_penalty=cfg.moment_penalty,
            auto_penalty=0,
            tolerance=0,
        )
        if axis in rotation:
            joint.prescribed_rotation = 1
            joint.rotation = curve(lambda t, h=rotation[axis]: math.radians(h(t)), linear=True)
        elif axis in moment:
            joint.moment = curve(lambda t, h=moment[axis]: -h(t), linear=True)
        if axis in slides:
            joint.prescribed_translation = 1
            joint.translation = curve(slides[axis], linear=False)
        elif axis == "e2" and "e2" in force and "e3" not in rotation:
            joint.force = curve(lambda t, h=force["e2"]: -h(t), linear=True)
            notes.append(
                "the force along e2 goes through the joints, because e2 turns with the free e3: it adds false moments of about the force x the slides"
            )
        rigid.add_rigid_connector(joint)

    for dof, c in zip(_FORCES, e3, strict=True):  # e3 is fixed in space
        if "e3" in force and abs(c) > 1e-12:
            rigid.add_rigid_load(feb.rigid.RigidForceLoad(rb=femur, dof=dof, value=curve(lambda t, c=float(c): c * force["e3"](t), linear=True)))
    if "e1" in force:  # fixed in the femur
        value = curve(force["e1"], linear=True)
        load = feb.rigid.RigidFollowerForceLoad(rb=femur, insertion=_vec(frame.femur_origin), force=feb.rigid.Value(lc=value.lc, text=_vec(e1)))
        rigid.add_rigid_load(load)
    if "e2" in force and "e3" in rotation:  # e2 turns about e3 by a known angle

        def along_e2(t: float, i: int) -> float:
            c = math.radians(rotation["e3"](t))
            return force["e2"](t) * float(math.cos(c) * e2[i] - math.sin(c) * e1[i])

        for i, dof in enumerate(_FORCES):
            if abs(e1[i]) > 1e-12 or abs(e2[i]) > 1e-12:
                rigid.add_rigid_load(feb.rigid.RigidForceLoad(rb=femur, dof=dof, value=curve(lambda t, i=i: along_e2(t, i), linear=False)))

    # Both ends of a spring are at one point: without a length its stiffness is the same in
    # every direction, and it has no force in the imaged pose.
    stiffness = [next((p.spring for p in phases if p.spring is not None), cfg.spring)]
    for p in phases:
        stiffness.append(stiffness[-1] if p.spring is None else p.spring)
    log_k = _History(time, np.log(stiffness))
    k = float(stiffness[0]) if len(set(stiffness)) == 1 else curve(lambda t: math.exp(log_k(t)), linear=False)
    for side, sign in (("minus", -1.0), ("plus", 1.0)):
        end = _vec(frame.femur_origin + sign * cfg.spring_arm * e1)
        rigid.add_rigid_connector(
            feb.rigid.RigidSpring(name=f"soft_spring_{side}", body_a=tibia, body_b=femur, k=k, insertion_a=end, insertion_b=end)
        )
    return JointPlan(duration=float(time[-1]), approximations=tuple(notes))


def _slides(frame: JointFrame, rotation: dict[Axis, _History], translation: dict[Axis, _History]) -> tuple[dict[Axis, Path1D], list[str]]:
    """The joints' slides d for the prescribed translations q, and what is not exact.

    With H0 the imaged H in the joint's axes and b the rotation about e2 (e1 . e3 = -sin b):
      q1 = d1 + H0x (cos b - 1) - (H0z + d3) sin b,   q2 = d2,   q3 = d3 - d1 sin b"""
    notes: list[str] = []
    out: dict[Axis, Path1D] = {}
    if not translation:
        return out, notes
    h0x, _, h0z = frame.axes @ (frame.femur_origin - frame.tibia_origin)
    tilt = rotation.get("e2")
    both = "e1" in translation and "e3" in translation
    if "e2" in translation:
        out["e2"] = translation["e2"]
    if tilt is not None and (both or tilt.zero):

        def solve(t: float) -> tuple[float, float]:
            s, c = math.sin(math.radians(tilt(t))), math.cos(math.radians(tilt(t)))
            q1 = translation["e1"](t) if "e1" in translation else 0.0
            q3 = translation["e3"](t) if "e3" in translation else 0.0
            # d1 - s d3 = q1 - h0x (c - 1) + h0z s;  -s d1 + d3 = q3
            r1 = q1 - h0x * (c - 1) + h0z * s
            d1 = (r1 + s * q3) / (c * c)
            return d1, q3 + s * d1

        if "e1" in translation:
            out["e1"] = lambda t: solve(t)[0]
        if "e3" in translation:
            out["e3"] = lambda t: solve(t)[1]
    else:
        for axis in ("e1", "e3"):
            if axis in translation:
                out[axis] = translation[axis]
                notes.append(f"translation {axis} is the joint's slide, not H . {axis}: they differ by about sin(rotation e2) x the other lengths")
    for axis in translation:
        if free := [a for a in AXES if a != axis and a not in rotation]:
            notes.append(f"the reaction to translation {axis} adds false moments of about the reaction x the slides about {', '.join(free)}")
    return out, notes


@dataclass(frozen=True)
class Poses:
    """Both bones in a solution, one row per converged time step."""

    time: Array  # (n,)
    femur: Array  # (n, 3) center of mass
    femur_rotation: Array  # (n, 3, 3) from the imaged pose
    tibia: Array
    tibia_rotation: Array

    def coordinates(self, frame: JointFrame) -> list[JointCoordinates]:
        """The joint coordinates (the centers of mass are the two origins; `add_joint` checks it)."""
        return [frame.coordinates(*pose) for pose in zip(self.femur, self.femur_rotation, self.tibia, self.tibia_rotation, strict=True)]


def read_poses(log: Path, femur: int, tibia: int) -> Poses:
    """From an FEBio log with `POSE_DATA` (and possibly more after it) of the rigid materials
    with these ids (their positions in the Material section, from 1)."""
    rows: dict[float, dict[int, list[float]]] = {}
    time = 0.0
    number = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
    record = re.compile(rf"^\s*(\d+)((?:[ ,]+{number}){{6,}})\s*$")
    for line in log.read_text(errors="replace").splitlines():
        if m := re.match(rf"\s*Time\s*=\s*({number})\s*$", line):
            time = float(m.group(1))
        elif (m := record.match(line)) and int(m.group(1)) in (femur, tibia):
            rows.setdefault(time, {})[int(m.group(1))] = [float(x) for x in re.split(r"[ ,]+", m.group(2).strip(" ,"))[:6]]
    times = sorted(t for t, found in rows.items() if len(found) == 2)
    if not times:
        raise ValueError(f"{log}: no rigid-body data for materials {femur} and {tibia}; log {POSE_DATA!r}")
    f, t = (np.array([rows[time][body] for time in times]) for body in (femur, tibia))
    turn_f, turn_t = (np.array([from_rotation_vector(v) for v in x[:, 3:]]) for x in (f, t))
    return Poses(np.array(times), f[:, :3], turn_f, t[:, :3], turn_t)
