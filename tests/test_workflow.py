"""Workflow glue: handles, stable ids, run registration, deferred spool ingest."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from biomech_sim_core.catalog import InMemoryCatalog
from biomech_sim_core.catalog.spool import ingest_spool
from biomech_sim_core.models import FileFormat, MeshMeta, SegmentationMeta
from biomech_sim_core.workflow import (
    RUN_ID_ENV,
    ArtifactHandle,
    WorkflowContext,
    stable_uuid,
    workflow_run_id,
)

from .conftest import GEOM


@pytest.fixture
def ctx(tmp_path, monkeypatch) -> WorkflowContext:
    monkeypatch.delenv(RUN_ID_ENV, raising=False)
    config = {
        "study": {"slug": "wf_test", "title": "Workflow test"},
        "storage": {
            "blob_root": str(tmp_path / "blobs"),
            "spool_dir": str(tmp_path / "spool"),
            "delta_root": str(tmp_path / "tables"),
            "scratch_root": str(tmp_path / "scratch"),
        },
    }
    return WorkflowContext.from_config(config, workflow_name="test", repo=tmp_path)


def test_stable_ids_and_run_id(ctx):
    assert ctx.subject_id("s0001") == stable_uuid("subject", "wf_test", "s0001")
    assert ctx.subject_id("s0001") != ctx.subject_id("s0002")
    assert workflow_run_id() is None  # jobs outside a registered run invent nothing
    run = ctx.register_run({})
    assert os.environ[RUN_ID_ENV] == str(run)  # inherited by jobs
    assert workflow_run_id() == run


def test_no_storage_touched_until_used(ctx, tmp_path):
    assert not (tmp_path / "blobs").exists() and not (tmp_path / "spool").exists()


def _two_steps(ctx: WorkflowContext, tmp_path: Path) -> tuple[Path, Path]:
    src = tmp_path / "seg.nii.gz"
    src.write_bytes(b"seg")
    with ctx.tracker().activity("ingest", "ingest", subject_id=ctx.subject_id("s1")) as act:
        seg = act.produce(
            src,
            name="segmentation",
            format=FileFormat.NIFTI,
            metadata=SegmentationMeta(geometry=GEOM, labels={1: "femur"}, method="manual"),
        )
    h1 = tmp_path / "handles" / "seg.json"
    ArtifactHandle(activity_id=act.id, artifacts={"segmentation": seg}).write(h1)

    seg = ArtifactHandle.read(h1).one("segmentation")
    with ctx.tracker().activity("mesh", "meshing", subject_id=ctx.subject_id("s1")) as act:
        p = act.use(seg, role="segmentation")
        assert p.name == "segmentation.nii.gz"  # original suffix preserved for readers
        (act.workdir / "m.vtu").write_bytes(b"mesh")
        mesh = act.produce(
            act.workdir / "m.vtu",
            name="mesh",
            format=FileFormat.VTU,
            metadata=MeshMeta(n_points=1, n_cells=1, cell_types=["tet4"]),
        )
    h2 = tmp_path / "handles" / "mesh.json"
    ArtifactHandle(activity_id=act.id, artifacts={"mesh": mesh}).write(h2)
    return h1, h2


def test_handles_chain_steps_and_spool_ingests(ctx, tmp_path):
    ctx.register_run({"s1": {"attributes": {"side": "left"}}})
    _, h2 = _two_steps(ctx, tmp_path)
    mesh = ArtifactHandle.read(h2).one("mesh")
    with pytest.raises(KeyError, match="has no artifact"):
        ArtifactHandle.read(h2).one("nope")

    cat = InMemoryCatalog()
    ingest_spool(ctx.storage.spool_dir, cat)
    assert ctx.study_id in cat.studies and ctx.subject_id("s1") in cat.subjects
    assert ctx.agent_id in cat.agents
    assert {cat.artifacts[i].name for i in cat.upstream(mesh.id)} == {"segmentation"}
    assert mesh.generated_by is not None
    act = cat.get_activity(mesh.generated_by)
    assert act.workflow_run_id == workflow_run_id() and act.agent_id == ctx.agent_id


def test_ingest_defers_out_of_order_records(ctx, tmp_path):
    """Clock skew between nodes can order a consumer before its producer."""
    _two_steps(ctx, tmp_path)
    spool = ctx.storage.spool_dir
    files = sorted(spool.glob("*-activity-*.json"))
    producer, consumer = files
    # Rename so the consumer sorts first.
    consumer.rename(spool / ("0" + consumer.name))
    cat = InMemoryCatalog()
    n = ingest_spool(spool, cat)
    assert n == len(list((spool / "done").glob("*.json")))
    assert not list(spool.glob("*.json"))  # everything ingested after retry
    assert producer.name in {p.name for p in (spool / "done").iterdir()}


def _git(repo: Path, *args: str) -> None:
    import subprocess

    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def prod_ctx(ctx, tmp_path, monkeypatch) -> WorkflowContext:
    """ctx with require_clean_tree, in a committed git repo, core installed from git."""
    from biomech_sim_core import workflow

    monkeypatch.setattr(workflow, "_local_core_install", lambda: None)
    _git(tmp_path, "init", "-q")
    (tmp_path / "Snakefile").write_text("# rules\n")
    _git(tmp_path, "add", "Snakefile")
    _git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    ctx.provenance = workflow.ProvenanceConfig(require_clean_tree=True)
    return ctx


def test_clean_tree_guard_allows_committed_code(prod_ctx):
    assert prod_ctx.register_run({}) is not None


def test_clean_tree_guard_refuses_unpinned_code(prod_ctx, tmp_path, monkeypatch):
    from biomech_sim_core import workflow

    (tmp_path / "Snakefile").write_text("# edited\n")
    with pytest.raises(workflow.UnpinnedCodeError, match="uncommitted"):
        prod_ctx.register_run({})
    assert not (tmp_path / "spool").exists()  # refused before recording anything

    _git(tmp_path, "checkout", "--", "Snakefile")
    monkeypatch.setattr(workflow, "_local_core_install", lambda: "file:///src/biomech_sim_core")
    with pytest.raises(workflow.UnpinnedCodeError, match="local directory"):
        prod_ctx.register_run({})

    prod_ctx.repo = tmp_path.parent / f"{tmp_path.name}_not_a_repo"  # outside the test's git repo
    prod_ctx.repo.mkdir()
    monkeypatch.setattr(workflow, "_local_core_install", lambda: None)
    with pytest.raises(workflow.UnpinnedCodeError, match="not a git checkout"):
        prod_ctx.register_run({})


def test_guard_off_by_default_and_from_config(tmp_path, ctx):
    assert ctx.provenance.require_clean_tree is False
    assert ctx.register_run({}) is not None  # tmp_path isn't even a git repo
    storage = {k: str(tmp_path / k) for k in ("blob_root", "spool_dir", "delta_root")}
    cfg = {"study": {"slug": "x", "title": "x"}, "storage": storage, "provenance": {"require_clean_tree": True}}
    assert WorkflowContext.from_config(cfg, workflow_name="t").provenance.require_clean_tree


def test_storage_paths_expand_variables_and_refuse_unset_ones(monkeypatch, tmp_path):
    """config/cluster.yaml's paths come from the site's environment ("Adapting to your site")."""
    from biomech_sim_core.workflow import expand_path

    monkeypatch.setenv("BIOMECH_SIM_SHARED", str(tmp_path))
    assert expand_path("$BIOMECH_SIM_SHARED/biomech_sim/blobs") == f"{tmp_path}/biomech_sim/blobs"
    assert expand_path(".biomech_sim/blobs") == ".biomech_sim/blobs"
    monkeypatch.delenv("BIOMECH_SIM_SHARED")
    with pytest.raises(ValueError, match="BIOMECH_SIM_SHARED is not set"):
        expand_path("${BIOMECH_SIM_SHARED}/biomech_sim/blobs")
