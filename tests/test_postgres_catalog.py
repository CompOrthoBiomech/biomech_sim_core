"""PostgresCatalog against a real server (ADR-0001): `docker compose up -d`, or set
BIOMECH_SIM_TEST_DATABASE_URL. Each test gets a fresh database with `schema.sql`;
skipped when no server answers.

The reference is `InMemoryCatalog`: the same spool ingested into both must read back
the same, so releases, signatures and GC agree whichever catalog a study uses."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")

from psycopg import sql

from biomech_sim_core.capture import Tracker
from biomech_sim_core.catalog import InMemoryCatalog
from biomech_sim_core.catalog.postgres import PostgresCatalog
from biomech_sim_core.catalog.signing import manifest_bytes
from biomech_sim_core.catalog.spool import SpoolCatalog, ingest_spool
from biomech_sim_core.catalog.standing import DraftCitationError
from biomech_sim_core.models import (
    Agent,
    AgentKind,
    Artifact,
    Blob,
    FileFormat,
    GenericMeta,
    ImageMeta,
    Release,
    ReleaseSignature,
    SoftwareEnvironment,
    Study,
    Subject,
    WorkflowRun,
)
from biomech_sim_core.models.common import digest_bytes
from biomech_sim_core.storage import LocalBlobStore

from .conftest import GEOM

SERVER = os.environ.get("BIOMECH_SIM_TEST_DATABASE_URL", "postgresql://biomech_sim:biomech_sim@localhost:5432/biomech_sim")


def _server_up() -> bool:
    try:
        psycopg.connect(SERVER, connect_timeout=2).close()
    except psycopg.OperationalError:
        return False
    return True


pytestmark = pytest.mark.skipif(not _server_up(), reason=f"no PostgreSQL at {SERVER} (docker compose up -d)")


@pytest.fixture
def pg() -> Iterator[PostgresCatalog]:
    name = f"bms_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(SERVER, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    dsn = psycopg.conninfo.make_conninfo(SERVER, dbname=name)
    cat = PostgresCatalog(dsn)
    cat.create_schema()
    yield cat
    with psycopg.connect(SERVER, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def spool(tmp_path: Path):
    """A study's spool: a record run with an ingest, a two-input analysis, a failed
    step and a tombstone; and a draft run building on it."""
    sp = SpoolCatalog(tmp_path / "spool")
    store = LocalBlobStore(tmp_path / "blobs")
    env = SoftwareEnvironment(python_version="3.13", platform="test", packages={"b": "2", "a": "1"})
    study = Study(slug="demo", title="Demo study")
    subject = Subject(study_id=study.id, pseudonym="s0001", attributes={"side": "left", "age": 42})
    agent = Agent(kind=AgentKind.PERSON, name="someone", username="someone")
    for _ in range(2):  # every workflow run repeats these
        sp.add_study(study)
        sp.add_subject(subject)
        sp.upsert_agent(agent)
    record = WorkflowRun(study_id=study.id, engine="snakemake", workflow_name="demo", workflow_version="abc", draft_reasons=[], records_outcome=True)
    sp.add_workflow_run(record)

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
    sp.add_primary_artifact(Blob(digest=digest, size_bytes=size), ct)

    tracker = Tracker(sp, store, study.id, environment=env, scratch_root=tmp_path, workflow_run_id=record.id, agent_id=agent.id)
    with tracker.activity("mask", "segmentation", subject_id=subject.id, parameters={"z": 1, "a": [3, 1], "nested": {"y": 0.1, "x": None}}) as act:
        act.use(ct, "image", materialize=False)
        (tmp_path / "mask.txt").write_text("mask")
        mask = act.produce(tmp_path / "mask.txt", name="mask", format=FileFormat.OTHER, metadata=GenericMeta(description="mask"))
    with tracker.activity("analyse", "analysis", subject_id=subject.id) as act:
        act.use(mask, "mask", materialize=False)  # inputs in this order, not sorted
        act.use(ct, "image", materialize=False)
        (tmp_path / "qoi.txt").write_text("4.2 MPa")
        qoi = act.produce(tmp_path / "qoi.txt", name="qoi", format=FileFormat.OTHER, metadata=GenericMeta(description="QoI"))
    with pytest.raises(RuntimeError), tracker.activity("broken", "analysis") as act:
        act.use(qoi, "qoi", materialize=False)
        raise RuntimeError("solver diverged")
    with tracker.activity("scratch", "analysis") as act:
        (tmp_path / "old.txt").write_text("old")
        old = act.produce(tmp_path / "old.txt", name="old", format=FileFormat.OTHER, metadata=GenericMeta(description="old"))
    sp.tombstone(old.id, "superseded")
    sp.end_workflow_run(record.id, "completed", record.started_at)
    sp.end_workflow_run(record.id, "aborted", record.started_at)  # the first ending stands

    draft = WorkflowRun(
        study_id=study.id, engine="snakemake", workflow_name="demo", workflow_version="abc-dirty", draft_reasons=["uncommitted changes"]
    )
    sp.add_workflow_run(draft)
    tracker = Tracker(sp, store, study.id, environment=env, scratch_root=tmp_path, workflow_run_id=draft.id)
    with tracker.activity("plot", "postprocess") as act:
        act.use(qoi, "qoi", materialize=False)
        (tmp_path / "plot.txt").write_text("plot")
        plot = act.produce(tmp_path / "plot.txt", name="plot", format=FileFormat.OTHER, metadata=GenericMeta(description="plot"))
    return sp.spool_dir, {"study": study, "ct": ct, "mask": mask, "qoi": qoi, "old": old, "plot": plot}


def _memory(spool_dir: Path) -> InMemoryCatalog:
    cat = InMemoryCatalog()
    ingest_spool(spool_dir, cat, move=False)
    return cat


def test_spool_reads_back_as_in_memory(pg, spool):
    spool_dir, _ = spool
    mem = _memory(spool_dir)
    n = ingest_spool(spool_dir, pg, move=False)
    assert n == len(list(spool_dir.glob("*.json")))
    snap = pg.snapshot()
    for table in (
        "studies",
        "subjects",
        "agents",
        "environments",
        "workflow_runs",
        "activities",
        "blobs",
        "artifacts",
        "tombstoned",
        "tombstone_reasons",
    ):
        assert getattr(snap, table) == getattr(mem, table), table
    assert ingest_spool(spool_dir, pg, move=False) == n  # re-ingest: idempotent
    assert pg.snapshot().activities == mem.activities


def test_queries_match_in_memory(pg, spool):
    spool_dir, a = spool
    mem = _memory(spool_dir)
    ingest_spool(spool_dir, pg, move=False)
    for name in ("ct", "mask", "qoi", "plot"):
        i = a[name].id
        assert pg.upstream(i) == mem.upstream(i) and pg.downstream(i) == mem.downstream(i), name
        assert pg.get_artifact(i) == mem.get_artifact(i)
    assert pg.get_activity(a["qoi"].generated_by) == mem.get_activity(a["qoi"].generated_by)
    assert pg.live_digests() == mem.live_digests()
    assert a["old"].digest not in pg.live_digests()
    with pytest.raises(KeyError):
        pg.get_artifact(uuid.uuid4())


def test_missing_input_raises_key_error_so_ingest_defers(pg, spool):
    spool_dir, a = spool
    act = _memory(spool_dir).activities[a["mask"].generated_by]
    pg.add_study(a["study"])
    with pytest.raises(KeyError, match=str(a["ct"].id)):
        pg.record_activity(act, [], [])  # its input, knee_ct, is not in this catalog
    assert not pg.snapshot().activities  # nothing of it was written


def test_unknown_run_and_artifact_raise_key_error(pg):
    with pytest.raises(KeyError):
        pg.end_workflow_run(uuid.uuid4(), "completed", Study(slug="x", title="x").created_at)
    with pytest.raises(KeyError):
        pg.tombstone(uuid.uuid4(), "?")


def test_releases_pin_and_sign_like_in_memory(pg, spool):
    spool_dir, a = spool
    mem = _memory(spool_dir)
    ingest_spool(spool_dir, pg, move=False)
    with pytest.raises(DraftCitationError, match="plot"):
        pg.add_release(Release(study_id=a["study"].id, name="draft", artifact_ids=frozenset({a["plot"].id})))
    release = Release(study_id=a["study"].id, name="paper", artifact_ids=frozenset({a["qoi"].id}))
    pg.add_release(release)
    mem.add_release(release)
    assert pg.pinned_artifact_ids() == mem.pinned_artifact_ids() == {a["qoi"].id, a["mask"].id, a["ct"].id}
    manifest = manifest_bytes(pg.snapshot(), release)
    assert manifest == manifest_bytes(mem, release)  # a signature verifies from either catalog

    sig = ReleaseSignature(release_id=release.id, manifest_digest=digest_bytes(manifest), signer="pi", key_fingerprint="SHA256:k", signature="sig")
    pg.add_release_signature(sig)
    assert pg.snapshot().release_signatures[release.id] == [sig]
    with pytest.raises(ValueError, match="already signed"):
        pg.add_release_signature(sig)
    with pytest.raises(ValueError, match="not over release"):
        pg.add_release_signature(sig.model_copy(update={"manifest_digest": "sha256:" + "0" * 64, "key_fingerprint": "SHA256:other"}))


def test_snapshot_of_one_study(pg, spool):
    spool_dir, a = spool
    ingest_spool(spool_dir, pg, move=False)
    other = Study(slug="other", title="Other")
    pg.add_study(other)
    assert set(pg.snapshot(a["study"].id).studies) == {a["study"].id}
    empty = pg.snapshot(other.id)
    assert set(empty.studies) == {other.id} and not empty.artifacts and not empty.activities


def test_schema_refuses_mutating_an_artifact(pg, spool):
    spool_dir, a = spool
    ingest_spool(spool_dir, pg, move=False)
    with psycopg.connect(pg.dsn) as conn, pytest.raises(psycopg.errors.RaiseException, match="immutable"):
        conn.execute("UPDATE artifact SET digest = %s WHERE id = %s", (a["ct"].digest, a["qoi"].id))
