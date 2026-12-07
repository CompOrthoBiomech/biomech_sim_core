"""The G&S joint, checked against FEBio: two rigid bones joined by springs."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import numpy as np
import pyfebio as feb
import pytest
from pydantic import ValidationError

from biomech_sim_core.grood_suntay import (
    AXES,
    POSE_DATA,
    JointFrame,
    JointPlan,
    JointSettings,
    Phase,
    _rot,
    add_joint,
    from_rotation_vector,
    read_poses,
)

FEBIO = shutil.which("febio4")
needs_febio = pytest.mark.skipif(FEBIO is None, reason="febio4 is not on PATH")

FRAME = JointFrame(np.array([1.0, -2.0, 25.0]), np.array([-2.0, 1.0, 0.0]), np.array([1.0, 0, 0]), np.array([0, 0, 1.0]))
K = 40.0
#: (tibial, femoral) ends of the springs, unloaded in the imaged pose
SPRINGS = [
    (np.array(a, dtype=float), np.array(b, dtype=float))
    for a, b in [
        ((-35, 0, -20), (-35, 5, 30)),
        ((35, 0, -20), (35, 5, 30)),
        ((-8, -15, 0), (-5, 15, 20)),
        ((8, 15, 0), (5, -15, 20)),
        ((-25, -20, 0), (-25, 10, 25)),
        ((25, 20, 0), (25, -10, 25)),
        ((-30, 15, 2), (25, 15, 14)),
        ((10, -25, 5), (-30, -22, 12)),
    ]
]


#: So soft that the results can be compared with the tissue springs alone.
SOFT = JointSettings(spring=1e-6)


def phase(name: str = "p", **kw) -> Phase:
    return Phase.model_validate({"name": name, **kw})


def bones(frame: JointFrame) -> feb.model.Model:
    model = feb.model.Model()
    tet = np.array([[-1, -1, -1], [1, -1, -1], [0, 1, -1], [0, 0, 1.0]])
    for k, (name, origin) in enumerate((("femur", frame.femur_origin), ("tibia", frame.tibia_origin))):
        model.mesh_.add_node_domain(feb.mesh.numpy_to_nodes(tet + origin, name=name, offset=4 * k))
        model.mesh_.add_element_domain(feb.mesh.numpy_to_elements(np.arange(1, 5)[None] + 4 * k, "tet4", name=name, offset=k))
        model.material_.add_material(feb.material.RigidBody(name=name, center_of_mass=",".join(map(str, origin))))
        model.meshdomains_.add_solid_domain(feb.meshdomains.SolidDomain(name=name, mat=name))
    return model


def run_joint(tmp_path: Path, phases: list[Phase], settings: JointSettings = SOFT, world: np.ndarray | None = None, time_steps: int = 20, **kw):
    """Solve in one analysis step; the joint coordinates and poses at the end of every phase.
    `world` turns the whole model in space. Poses are given back in the joint's axes."""
    w = np.eye(3) if world is None else world
    frame = JointFrame(w @ FRAME.femur_origin, w @ FRAME.tibia_origin, w @ FRAME.e1, w @ FRAME.e3)
    model = bones(frame)
    plan = add_joint(model, frame, phases, settings=settings, **kw)
    assert model.rigid_ is not None and model.output_ is not None
    for i, (a, b) in enumerate(SPRINGS):
        ends = [",".join(map(str, w @ x)) for x in (a, b)]
        spring = feb.rigid.RigidSpring(
            name=f"tissue{i}", body_a="tibia", body_b="femur", k=K, insertion_a=ends[0], insertion_b=ends[1], free_length=float(np.linalg.norm(b - a))
        )
        model.rigid_.add_rigid_connector(spring)
    n = round(time_steps * plan.duration)
    # Broyden: FEBio 4.13's stiffness for a prescribed joint rotation is inexact (ADR-0020)
    solver = feb.control.SolidSolver(
        dtol=1e-6, etol=1e-12, max_refs=60, qn_method=feb.control.BroydenMethod(max_ups=10), symmetric_stiffness="non-symmetric"
    )
    model.control_ = feb.control.Control(time_steps=n, step_size=plan.duration / n, time_stepper=None, solver=solver)
    model.output_.add_logfile(feb.output.OutputLogfile(rigid_body_data=[feb.output.DataEntry(data=POSE_DATA, text="1,2")]))
    model.save(tmp_path / "joint.feb")
    assert FEBIO is not None
    proc = subprocess.run([FEBIO, "-i", "joint.feb", "-silent"], cwd=tmp_path, capture_output=True, text=True, check=False)
    log = (tmp_path / "joint.log").read_text() if (tmp_path / "joint.log").exists() else proc.stdout
    assert "N O R M A L" in log, log[-3000:]
    poses = read_poses(tmp_path / "joint.log", femur=1, tibia=2)
    coordinates = poses.coordinates(frame)
    out, end = [], 0.0
    for p in phases:
        end += p.duration
        k = int(np.argmin(np.abs(poses.time - end)))
        assert poses.time[k] == pytest.approx(end)
        pose = (w.T @ poses.femur[k], w.T @ poses.femur_rotation[k] @ w, w.T @ poses.tibia[k], w.T @ poses.tibia_rotation[k] @ w)
        np.testing.assert_allclose(FRAME.coordinates(*pose).translation, coordinates[k].translation, atol=1e-6)
        out.append((FRAME.coordinates(*pose), pose))
    return plan, out


def spring_load(pose) -> tuple[np.ndarray, np.ndarray]:
    """Of the springs on the femur: force, and moment about its origin."""
    xf, rf, xt, rt = pose
    force, mf = np.zeros(3), np.zeros(3)
    for a, b in SPRINGS:
        pa, pb = xt + rt @ (a - FRAME.tibia_origin), xf + rf @ (b - FRAME.femur_origin)
        length = np.linalg.norm(pb - pa)
        f = -K * (length - np.linalg.norm(b - a)) * (pb - pa) / length
        force += f
        mf += np.cross(pb - xf, f)
    return force, mf


def check(result, spec: Phase, moments: bool = True) -> None:
    """Prescribed values are reached; free ones are in equilibrium with the given loads."""
    q, pose = result
    np.testing.assert_allclose(pose[2], FRAME.tibia_origin, atol=1e-9)  # the tibia stays
    np.testing.assert_allclose(pose[3], np.eye(3), atol=1e-9)
    force, mf = spring_load(pose)
    for i, axis in enumerate(AXES):
        for motion, value in ((spec.rotation, q.rotation), (spec.translation, q.translation)):
            if (given := motion.get(axis)) is not None and given != "hold":
                # the joints give by force / 1e5 N/mm
                assert value[i] == pytest.approx(given, abs=2e-3 if motion is spec.rotation else 1e-2), axis
        if moments and axis not in spec.rotation:
            assert mf @ q.axes[i] == pytest.approx(-spec.moment.get(axis, 0.0), abs=1.0), f"moment {axis}"
    # What is left of the forces is the reaction, along the prescribed axes only.
    left = force + sum((spec.force.get(a, 0.0) * q.axes[i] for i, a in enumerate(AXES)), np.zeros(3))
    if not spec.translation:
        np.testing.assert_allclose(left, 0, atol=0.02)


def test_coordinates_are_the_joint_sequence_in_any_frame():
    a, b, c = np.radians([50.0, -7.0, 18.0])
    world = from_rotation_vector([0.3, -0.5, 0.2])
    frame = JointFrame(world @ FRAME.femur_origin, world @ FRAME.tibia_origin, world @ FRAME.e1, world @ FRAME.e3)
    moved = from_rotation_vector([-0.4, 0.1, 0.9])  # both bones together: no change
    rf = moved @ world @ _rot(2, c) @ _rot(1, b) @ _rot(0, a) @ world.T
    q = frame.coordinates(np.array([3.0, 4, 5]), rf, np.array([1.0, 1, 1]), moved)
    np.testing.assert_allclose(q.rotation, [50.0, -7.0, 18.0], atol=1e-9)
    np.testing.assert_allclose(q.axes @ np.array([2.0, 3, 4]) - frame.axes @ (frame.femur_origin - frame.tibia_origin), q.translation)
    np.testing.assert_allclose(q.axes[1], np.cross(q.axes[2], q.axes[0]) / np.cos(b), atol=1e-12)


EXACT = {
    "everything prescribed, two phases": [
        phase("a", rotation={"e1": 60, "e2": 8, "e3": -15}, translation={"e1": 2, "e2": -3, "e3": 1.5}),
        phase("b", duration=0.5, rotation={"e1": 40, "e2": -4, "e3": "hold"}, translation={"e1": "hold", "e2": -2, "e3": 0}),
    ],
    "everything free": [phase(force={"e3": -100})],
    "all rotations prescribed": [phase(rotation={"e1": 30, "e2": 6, "e3": 10}, force={"e1": 20, "e2": -30, "e3": -50})],
    "flexion free": [phase(rotation={"e2": 4, "e3": 10}, moment={"e1": 400}, force={"e3": -30})],
    "varus free while e3 moves": [phase(rotation={"e1": 30, "e3": 10}, moment={"e2": -3000}, force={"e1": 10, "e3": -50})],
    "passive flexion": [phase(rotation={"e1": 60}, moment={"e2": 6000, "e3": 4000}, force={"e3": -50})],
    "load, then flex passively": [
        phase("load", rotation={"e1": 0}, force={"e3": -300}),
        phase("flex", rotation={"e1": 30}, force={"e1": 20, "e3": -300}),
        phase("varus", rotation={"e1": "hold"}, moment={"e2": 6000}, force={"e3": -300}),
    ],
}


@needs_febio
@pytest.mark.parametrize("name", EXACT)
def test_exact_combinations(tmp_path, name):
    # Prescribing everything takes thousands of N here, which the usual joints give way to.
    stiff = JointSettings(spring=1e-6, force_penalty=1e7, moment_penalty=1e10)
    plan, results = run_joint(tmp_path, EXACT[name], settings=stiff if "everything prescribed" in name else SOFT)
    assert plan.approximations == ()
    for result, spec in zip(results, EXACT[name], strict=True):
        check(result, spec)


@needs_febio
def test_the_model_can_have_any_orientation(tmp_path):
    """No need to build it in the joint's axes."""
    spec = EXACT["passive flexion"]
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    _, [(straight, _)] = run_joint(tmp_path / "a", spec)
    _, [turned] = run_joint(tmp_path / "b", spec, world=from_rotation_vector([0.3, -0.5, 2.0]))
    check(turned, spec[0])
    np.testing.assert_allclose(turned[0].rotation, straight.rotation, atol=1e-4)
    np.testing.assert_allclose(turned[0].translation, straight.translation, atol=1e-4)


@needs_febio
def test_fading_springs_do_not_change_the_result(tmp_path):
    def flex(**spring):
        load = {"rotation": {"e1": 0}, "force": {"e3": -150}}
        return [
            phase("load", spring=10, **load),
            phase("fade", rotation={"e1": 0}, force={"e3": -300}, **spring),
            phase("flex", rotation={"e1": 45}, force={"e3": -300}),
        ]

    results = {}
    for name, spring in {"kept": {}, "faded": {"spring": 1e-5}}.items():
        (tmp_path / name).mkdir()
        _, results[name] = run_joint(tmp_path / name, flex(**spring))
    check(results["faded"][2], flex()[2])
    assert abs(results["kept"][2][0].rotation[2] - results["faded"][2][0].rotation[2]) > 0.5  # they matter if kept


@needs_febio
def test_a_prescribed_translation_with_free_rotations_is_approximate(tmp_path):
    spec = phase(rotation={"e1": 20}, translation={"e2": -2}, force={"e3": -50})
    plan, [result] = run_joint(tmp_path, [spec])
    assert len(plan.approximations) == 1 and "false moments" in plan.approximations[0]
    check(result, spec, moments=False)


@needs_febio
def test_a_recorded_path_puts_another_solve_in_the_same_pose(tmp_path):
    """As the mesh convergence study does: the finest mesh settles, the others follow its path."""
    held = {"e1": 0, "e2": 0, "e3": 0}
    (tmp_path / "free").mkdir()
    (tmp_path / "replay").mkdir()
    _, [(free, _)] = run_joint(tmp_path / "free", [phase(rotation=held, force={"e1": 20, "e2": -30, "e3": -50})])
    paths = {a: ([0.0, 1.0], [0.0, free.translation[i]]) for i, a in enumerate(AXES[:2])}
    plan, [(replayed, _)] = run_joint(tmp_path / "replay", [phase(rotation=held, force={"e3": -50})], translation_paths=paths)
    assert plan.approximations == ()
    np.testing.assert_allclose(replayed.translation, free.translation, atol=2e-3)


def planned(*phases: Phase, frame: JointFrame = FRAME, **kw) -> tuple[feb.model.Model, JointPlan]:
    model = bones(FRAME)
    assert model.loaddata_ is not None
    model.loaddata_.add_load_curve(feb.loaddata.LoadCurve(id=1, points=feb.loaddata.CurvePoints(points=["0,0", "1,1"])))
    return model, add_joint(model, frame, phases, **kw)


def test_loads_continue_across_phases_and_ramp_off():
    held = {"rotation": {"e1": 0, "e2": 0, "e3": 0}}
    phases = [phase("a", force={"e3": -100}, **held), phase("b", duration=2, force={"e3": -300}, **held), phase("c", **held)]
    model, plan = planned(*phases)
    assert plan.duration == 4 and model.rigid_ is not None and model.loaddata_ is not None
    [load] = model.rigid_.all_rigid_loads
    assert isinstance(load, feb.rigid.RigidForceLoad) and load.rb == "femur"
    curves = {c.id: c.points.points for c in model.loaddata_.load_controllers if isinstance(c, feb.loaddata.LoadCurve)}
    assert sorted(curves) == list(range(1, len(curves) + 1))  # FEBio wants them without gaps
    assert load.value.lc is not None
    assert [tuple(map(float, p.split(","))) for p in curves[load.value.lc]] == [(0, 0), (1, -100), (3, -300), (4, 0)]


def test_what_is_not_exact_is_said():
    def notes(**kw):
        return planned(phase(**kw))[1].approximations

    turned = {"e1": 30, "e2": 5, "e3": 10}
    assert notes(rotation=turned, translation={"e1": 1, "e2": 1, "e3": 1}) == ()
    assert notes(rotation=turned, translation={"e2": 1}) == ()
    assert notes(rotation={**turned, "e2": 0}, translation={"e3": 1}) == ()
    [note] = notes(rotation=turned, translation={"e3": 1})  # how far the femur slides along the tilted e1 is not known
    assert "not H . e3" in note
    [note] = notes(rotation={"e1": 30}, force={"e2": 10})
    assert "force along e2" in note


def test_what_is_not_possible_is_refused():
    with pytest.raises(ValueError, match="prescribed in some phases but not in 'b'"):
        planned(phase("a", rotation={"e2": 0}), phase("b"))
    with pytest.raises(ValidationError, match="both a motion and a force"):
        phase(translation={"e3": 1}, force={"e3": -10})
    with pytest.raises(ValueError, match="unique"):
        planned(phase(), phase())
    with pytest.raises(ValueError, match="femur: center_of_mass"):
        planned(phase(), frame=JointFrame(FRAME.femur_origin + 1, FRAME.tibia_origin, FRAME.e1, FRAME.e3))
    with pytest.raises(ValueError, match="tibia: center_of_mass"):
        planned(phase(), frame=JointFrame(FRAME.femur_origin, FRAME.tibia_origin + 1, FRAME.e1, FRAME.e3))
    with pytest.raises(ValueError, match="no rigid material"):
        planned(phase(), femur="thigh")
    with pytest.raises(ValueError, match="must not give it"):
        planned(phase(rotation={"e1": 0}, force={"e1": 5}), translation_paths={"e1": ([0, 1], [0, 1])})
    with pytest.raises(ValueError, match="increasing times"):
        planned(phase(), translation_paths={"e2": ([0, 0], [0, 1])})
    with pytest.raises(ValueError, match="perpendicular"):
        JointFrame(FRAME.femur_origin, FRAME.tibia_origin, np.array([1.0, 0, 0.1]), np.array([0, 0, 1.0]))
