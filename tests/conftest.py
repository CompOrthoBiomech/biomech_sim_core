from __future__ import annotations

from pathlib import Path

import pytest

from biomech_sim_core.capture import Tracker
from biomech_sim_core.catalog import InMemoryCatalog
from biomech_sim_core.models import (
    Artifact,
    Blob,
    FileFormat,
    GenericMeta,
    ImageGeometry,
    ImageMeta,
    SimulationResultMeta,
    SoftwareEnvironment,
    SolverRef,
    Study,
    Subject,
    WorkflowRun,
)
from biomech_sim_core.storage import LocalBlobStore
from biomech_sim_core.workflow import RUN_ID_ENV, ArtifactHandle, WorkflowContext

GEOM = ImageGeometry(
    size=(4, 4, 4),
    spacing=(0.5, 0.5, 0.5),
    origin=(0.0, 0.0, 0.0),
    direction=(1, 0, 0, 0, 1, 0, 0, 0, 1),
    pixel_type="16-bit signed integer",
)


@pytest.fixture
def env() -> SoftwareEnvironment:
    return SoftwareEnvironment(python_version="3.12", platform="test", packages={"x": "1"})


@pytest.fixture
def world(tmp_path: Path, env: SoftwareEnvironment):
    catalog = InMemoryCatalog()
    store = LocalBlobStore(tmp_path / "blobs")
    study = Study(slug="demo", title="Demo study")
    subject = Subject(study_id=study.id, pseudonym="s0001")
    catalog.add_study(study)
    catalog.add_subject(subject)
    run = WorkflowRun(study_id=study.id, engine="python", workflow_name="demo", workflow_version="abc123", draft_reasons=[])
    catalog.add_workflow_run(run)  # a record run (ADR-0015), so its outputs may be released
    tracker = Tracker(catalog, store, study.id, environment=env, scratch_root=tmp_path, workflow_run_id=run.id)

    # Primary (ingested) image
    img = tmp_path / "ct.nrrd"
    img.write_bytes(b"fake nrrd bytes")
    digest, size = store.put_file(img)
    ct = Artifact(
        study_id=study.id,
        subject_id=subject.id,
        name="knee_ct",
        digest=digest,
        size_bytes=size,
        format=FileFormat.NRRD,
        metadata=ImageMeta(modality="CT", geometry=GEOM),
    )
    catalog.add_primary_artifact(Blob(digest=digest, size_bytes=size), ct)
    return {
        "catalog": catalog,
        "store": store,
        "study": study,
        "subject": subject,
        "tracker": tracker,
        "ct": ct,
    }


@pytest.fixture
def study(tmp_path, monkeypatch) -> Path:  # used by the dashboard tests
    """A study with a segmentation and two runs converting it to an HDF5 result; the
    handle points at the second run's result (the first is superseded)."""
    pytest.importorskip("vtk")
    import importlib.util

    spec = importlib.util.spec_from_file_location("_febio_result_tests", Path(__file__).with_name("test_febio_result.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    write_result = module.write_result

    monkeypatch.delenv(RUN_ID_ENV, raising=False)
    root = tmp_path / "study"
    (root / "config").mkdir(parents=True)
    (root / "config" / "config.yaml").write_text("storage:\n  blob_root: .bms/blobs\n  spool_dir: .bms/spool\n")
    storage = {
        k: str(root / ".bms" / {"blob_root": "blobs", "spool_dir": "spool"}.get(k, k))
        for k in ("spool_dir", "delta_root", "scratch_root", "blob_root")
    }
    ctx = WorkflowContext.from_config({"study": {"slug": "demo", "title": "Demo knee"}, "storage": storage}, "demo_wf", repo=root)
    ctx.register_run({"knee007": {}})
    subject = ctx.subject_id("knee007")
    seg_file = tmp_path / "seg.nrrd"
    seg_file.write_bytes(b"segmentation")
    with ctx.tracker().activity("ingest_segmentation", "ingest", subject_id=subject) as act:
        seg = act.produce(seg_file, name="segmentation", format=FileFormat.OTHER, metadata=GenericMeta(description="labels"))
    ArtifactHandle(activity_id=act.id, artifacts={"seg": seg}).write(root / "handles" / "knee007" / "seg.json")
    for i in (1, 2):
        path = tmp_path / f"r{i}.hdf5"
        write_result(path)
        path.write_bytes(path.read_bytes() + bytes(i))  # distinct blobs
        with ctx.tracker().activity("xplt_to_hdf5", "conversion", subject_id=subject, parameters={"run": i}) as act:
            act.use(seg, "segmentation", materialize=False)
            meta = SimulationResultMeta(solver=SolverRef(name="febio", version="4.13.0"), converged=True)
            res = act.produce(path, name="febio_result_hdf5", format=FileFormat.HDF5, metadata=meta)
    ArtifactHandle(activity_id=act.id, artifacts={"hdf5": res}).write(root / "handles" / "knee007" / "hdf5.json")
    return root
