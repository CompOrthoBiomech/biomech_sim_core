"""End-to-end toy pipeline: CT -> segmentation -> mesh -> FEBio result."""

from __future__ import annotations

from datetime import timedelta

import pytest

from biomech_sim_core.gc import execute_gc, plan_gc
from biomech_sim_core.models import (
    ActivityStatus,
    FileFormat,
    MeshMeta,
    PhiLevel,
    Release,
    SegmentationMeta,
    SimulationResultMeta,
    SolverRef,
)

from .conftest import GEOM


def run_pipeline(w):
    t, ct = w["tracker"], w["ct"]

    with t.activity(
        "segment_knee",
        "segmentation",
        subject_id=w["subject"].id,
        parameters={"model": "nnunet-knee", "fold": 0},
    ) as act:
        ct_path = act.use(ct, role="image")
        assert ct_path.read_bytes() == b"fake nrrd bytes"
        out = act.workdir / "seg.nrrd"
        out.write_bytes(b"labels")
        seg = act.produce(
            out,
            name="knee_seg",
            format=FileFormat.NRRD,
            metadata=SegmentationMeta(geometry=GEOM, labels={1: "femur", 2: "tibia"}, method="automatic"),
        )

    with t.activity("mesh_tibia", "meshing", parameters={"edge_mm": 0.8}) as act:
        act.use(seg, role="segmentation")
        out = act.workdir / "tibia.vtu"
        out.write_bytes(b"mesh")
        mesh = act.produce(
            out,
            name="tibia_mesh",
            format=FileFormat.VTU,
            subject_id=seg.subject_id,
            metadata=MeshMeta(n_points=100, n_cells=300, cell_types=["tet4"]),
        )

    with t.activity("simulate", "simulation", parameters={"load_N": 700}) as act:
        act.use(mesh, role="mesh")
        out = act.workdir / "run.xplt"
        out.write_bytes(b"results")
        res = act.produce(
            out,
            name="gait_result",
            format=FileFormat.FEBIO_XPLT,
            subject_id=mesh.subject_id,
            metadata=SimulationResultMeta(solver=SolverRef(name="febio", version="4.8"), converged=True),
        )
    return seg, mesh, res


def test_lineage(world):
    seg, mesh, res = run_pipeline(world)
    cat = world["catalog"]
    assert cat.upstream(res.id) == {mesh.id, seg.id, world["ct"].id}
    assert cat.downstream(world["ct"].id) == {seg.id, mesh.id, res.id}
    act = cat.get_activity(res.generated_by)
    assert act.status is ActivityStatus.SUCCEEDED
    assert act.environment_id == world["tracker"].environment.id


def test_phi_level_propagates(world):
    seg, mesh, res = run_pipeline(world)
    assert {seg.phi_level, mesh.phi_level, res.phi_level} == {PhiLevel.DEIDENTIFIED}


def test_failed_activity_recorded_without_outputs(world):
    t, cat = world["tracker"], world["catalog"]
    n_before = len(cat.artifacts)
    with pytest.raises(RuntimeError), t.activity("simulate", "simulation") as act:
        act.use(world["ct"], role="image")
        out = act.workdir / "partial.xplt"
        out.write_bytes(b"partial")
        act.produce(
            out,
            name="partial",
            format=FileFormat.FEBIO_XPLT,
            metadata=SimulationResultMeta(solver=SolverRef(name="febio", version="4.8"), converged=False),
        )
        raise RuntimeError("solver crashed")
    failed = [a for a in cat.activities.values() if a.status is ActivityStatus.FAILED]
    assert len(failed) == 1 and "solver crashed" in failed[0].error
    assert len(cat.artifacts) == n_before  # no outputs registered


def test_non_json_parameters_fail_before_work_runs(world):
    t, cat = world["tracker"], world["catalog"]
    n_before = len(cat.activities)
    ran = False
    with pytest.raises(ValueError), t.activity("simulate", "simulation", parameters={"bad": object()}):
        ran = True
    assert not ran and len(cat.activities) == n_before


def test_gc_only_removes_unreferenced_and_respects_pins(world):
    _seg, mesh, res = run_pipeline(world)
    cat, store = world["catalog"], world["store"]

    # The failed run above left an orphan blob; simulate that here too.
    orphan = world["tracker"].scratch_root / "orphan.bin"
    orphan.write_bytes(b"orphan")
    orphan_digest, _ = store.put_file(orphan)

    # Grace period protects freshly written blobs.
    assert plan_gc(cat, store, grace=timedelta(days=1)).digests == ()

    # Pin the result (and its upstream), tombstone the mesh: mesh must survive.
    cat.add_release(Release(study_id=world["study"].id, name="paper", artifact_ids=frozenset({res.id})))
    cat.tombstone(mesh.id)
    plan = plan_gc(cat, store, grace=timedelta(seconds=-1))
    assert plan.digests == (orphan_digest,)
    assert execute_gc(plan, cat, store) == [orphan_digest]
    assert store.exists(mesh.digest) and not store.exists(orphan_digest)
