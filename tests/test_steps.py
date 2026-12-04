"""Shared workflow steps (biomech_sim_core.steps) without Snakemake or real tools.

kneemesh (`steps.geometry`) is exercised by the reference workflows, not here.
"""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Any

import h5py
import numpy as np
import polars as pl
import pytest
import SimpleITK as sitk
from pyfebio.model import Model

from biomech_sim_core.catalog import InMemoryCatalog
from biomech_sim_core.catalog.spool import ingest_spool
from biomech_sim_core.models import CoordinateFrame, FileFormat, MeshMeta, ModelDefinitionMeta, SegmentationMeta, SimulationResultMeta
from biomech_sim_core.remote import RemoteRunner
from biomech_sim_core.steps import febio, ingest, qoi
from biomech_sim_core.workflow import RUN_ID_ENV, ArtifactHandle, WorkflowContext

from .test_remote import CONFIG, ENDED, LOG, RUNNING, FakeSsh

FRAME = CoordinateFrame(name="scan 2", convention="RAS")
FEBIO_CFG: dict[str, Any] = {
    "executable": "febio4",
    "version": "4.x",
    "units": {"length": "mm", "force": "N", "time": "s", "mass": "tonne", "pressure": "MPa"},
    "model": {"stiffness": 1.0},
}

#: Stands in for febio4: writes the -o log and the -p plot file, exits with $FAKE_EXIT.
FAKE_FEBIO = """#!/bin/sh
while [ $# -gt 0 ]; do case "$1" in -p) X="$2"; shift;; -o) L="$2"; shift;; esac; shift; done
printf 'FEBio version 4.13.0\\n%s\\n' "$FAKE_LOG" > "$L"
[ -n "$FAKE_NO_PLOT" ] || printf 'xplt' > "$X"
exit "${FAKE_EXIT:-0}"
"""


@pytest.fixture
def ctx(tmp_path, monkeypatch) -> WorkflowContext:
    monkeypatch.delenv(RUN_ID_ENV, raising=False)
    storage = {k: str(tmp_path / k) for k in ("blob_root", "spool_dir", "delta_root", "scratch_root")}
    return WorkflowContext.from_config({"study": {"slug": "steps_test", "title": "t"}, "storage": storage}, workflow_name="t", repo=tmp_path)


@pytest.fixture
def mesh_handle(ctx, tmp_path) -> Path:
    with ctx.tracker().activity("mesh", "meshing", subject_id=ctx.subject_id("s1")) as act:
        arts = {}
        for s in ("femur", "tibia"):
            (act.workdir / f"{s}.vtu").write_bytes(s.encode())
            meta = MeshMeta(n_points=1, n_cells=1, cell_types=["tri3"], frame=FRAME, contains_facial_surface=s == "tibia")
            arts[s] = act.produce(act.workdir / f"{s}.vtu", name=f"{s}_mesh", format=FileFormat.VTU, metadata=meta)
    path = tmp_path / "handles" / "mesh.json"
    ArtifactHandle(activity_id=act.id, artifacts=arts).write(path)
    return path


def study_model(mesh_paths: dict[str, Path], params: dict[str, Any]) -> Model:
    """A study's build function: sees every mesh by structure, and the params."""
    assert {p.read_bytes() for p in mesh_paths.values()} == {b"femur", b"tibia"}
    assert params == {"stiffness": 1.0}
    return Model()


def _activity(ctx: WorkflowContext, art_generated_by):
    cat = InMemoryCatalog()
    ingest_spool(ctx.storage.spool_dir, cat, move=False)
    return cat.get_activity(art_generated_by)


def test_ingest_segmentation(ctx, tmp_path):
    img = sitk.Image(4, 4, 4, sitk.sitkUInt8)
    img[1, 1, 1] = 1
    seg = tmp_path / "knee.nrrd"
    sitk.WriteImage(img, seg)
    out = tmp_path / "handles" / "seg.json"
    ingest.segmentation(ctx, "s1", seg, {"femur": 1}, {"name": "test", "phi_level": "deidentified"}, out)
    art = ArtifactHandle.read(out).one("segmentation")
    assert art.format is FileFormat.NRRD and isinstance(art.metadata, SegmentationMeta)
    assert art.metadata.labels == {1: "femur"}


def test_build_model_records_the_study_builder(ctx, mesh_handle, tmp_path):
    out = tmp_path / "handles" / "model.json"
    febio.build_model(ctx, "s1", mesh_handle, FEBIO_CFG, out, build=study_model)
    art = ArtifactHandle.read(out).one("model")
    assert art.format is FileFormat.FEBIO_FEB and isinstance(art.metadata, ModelDefinitionMeta)
    assert art.metadata.summary["structures"] == ["femur", "tibia"]
    assert art.metadata.frame == FRAME and art.metadata.contains_facial_surface  # from its meshes
    assert art.generated_by is not None
    assert _activity(ctx, art.generated_by).code_ref == f"{__name__}:study_model"


@pytest.mark.parametrize(
    ("exit_code", "log", "converged"),
    [(0, " N O R M A L   T E R M I N A T I O N", True), (1, " E R R O R   T E R M I N A T I O N", False)],
)
def test_run_records_convergence(ctx, mesh_handle, tmp_path, monkeypatch, exit_code, log, converged):
    exe = tmp_path / "febio4"
    exe.write_text(FAKE_FEBIO)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("FAKE_EXIT", str(exit_code))
    monkeypatch.setenv("FAKE_LOG", log)
    model = tmp_path / "handles" / "model.json"
    febio.build_model(ctx, "s1", mesh_handle, FEBIO_CFG, model, build=study_model)

    out = tmp_path / "handles" / "run.json"
    febio.run(ctx, "s1", model, {**FEBIO_CFG, "executable": str(exe)}, 2, out)
    handle = ArtifactHandle.read(out)
    meta = handle.one("xplt").metadata
    assert isinstance(meta, SimulationResultMeta)
    assert meta.converged is converged and meta.solver.version == "4.13.0"
    assert meta.frame == FRAME and meta.contains_facial_surface  # the model's
    assert handle.one("log").name == "febio_log"

    monkeypatch.setenv("FAKE_LOG", "------- converged at time : 0.8")  # killed: the log just stops
    with pytest.raises(RuntimeError, match="stopped or crashed"):
        febio.run(ctx, "s1", model, {**FEBIO_CFG, "executable": str(exe)}, 2, tmp_path / "handles" / "run3.json")
    cat = InMemoryCatalog()
    ingest_spool(ctx.storage.spool_dir, cat, move=False)
    [stopped] = [a for a in cat.activities.values() if a.status.value == "failed"]
    assert [a.name for a in cat.artifacts.values() if a.generated_by == stopped.id] == ["febio_log"]  # no partial plot file

    monkeypatch.setenv("FAKE_NO_PLOT", "1")  # FEBio could not start: the activity fails
    with pytest.raises(RuntimeError, match="no plot file"):
        febio.run(ctx, "s1", model, {**FEBIO_CFG, "executable": str(exe)}, 2, tmp_path / "handles" / "run2.json")


def test_febio_step_records_the_remote_machine(ctx, mesh_handle, tmp_path, monkeypatch):
    ssh = FakeSsh(tmp_path / "there", [RUNNING, ENDED], {"run.xplt": b"xplt", "run.log": LOG.encode()})
    ctx.remote_febio = CONFIG
    monkeypatch.setattr(febio, "RemoteRunner", lambda config: RemoteRunner(config, ssh))
    monkeypatch.setattr(febio, "run_job", lambda config, *args, **kw: RemoteRunner(config, ssh).run(*args, **kw))
    model, out = tmp_path / "model.json", tmp_path / "run.json"
    febio.build_model(ctx, "s1", mesh_handle, FEBIO_CFG, model, build=study_model)
    febio.run(ctx, "s1", model, {**FEBIO_CFG, "executable": "not used here"}, 12, out)
    handle = ArtifactHandle.read(out)
    meta = handle.one("xplt").metadata
    assert isinstance(meta, SimulationResultMeta) and meta.converged and meta.solver.version == "4.13.0"
    catalog = InMemoryCatalog()
    ingest_spool(ctx.storage.spool_dir, catalog, move=False)
    assert handle.activity_id is not None
    activity = catalog.get_activity(handle.activity_id)
    machine = activity.parameters["remote"]
    assert isinstance(machine, dict) and machine["host"] == "box" and machine["computer_name"] == "BOX"
    assert activity.environment_id is not None
    tool = catalog.environments[activity.environment_id].tools[0]
    assert tool.path == "box:C:\\FEBio\\febio4.exe" and tool.digest == "sha256:" + "ab" * 32


def test_qoi_extract_summarises_every_variable(ctx, tmp_path):
    h5 = tmp_path / "run.hdf5"
    with h5py.File(h5, "w") as f:
        for state, scale in (("0", 0.0), ("1", 1.0)):
            g = f.create_group(f"states/{state}")
            g.attrs["time"] = [float(state)]
            g["node_data/displacement/all"] = scale * np.array([[3.0, 4.0, 0.0], [0.0, 0.0, 0.0]])
    with ctx.tracker().activity("convert", "conversion", subject_id=ctx.subject_id("s1")) as act:
        art = act.produce(h5, name="febio_result_hdf5", format=FileFormat.HDF5, metadata=MeshMeta(n_points=2, n_cells=0, cell_types=[]))
    handle = tmp_path / "handles" / "hdf5.json"
    ArtifactHandle(activity_id=act.id, artifacts={"hdf5": art}).write(handle)

    out = tmp_path / "handles" / "qois.json"
    qoi.extract(ctx, "s1", handle, {"variables": []}, out)
    pq = ArtifactHandle.read(out).one("qois")
    with ctx.tracker().activity("read", "analysis") as act:
        df = pl.read_parquet(act.use(pq, role="qois"))
    assert df.sort("state")["max"].to_list() == [0.0, 5.0]  # vector norm per node
    assert set(df["subject"]) == {"s1"}
