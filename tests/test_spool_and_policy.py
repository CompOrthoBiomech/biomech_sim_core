"""Spool-and-sync (HPC without DB access), head/neck guard, V&V40 models."""

from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import ValidationError

from biomech_sim_core.capture import Tracker
from biomech_sim_core.catalog import InMemoryCatalog
from biomech_sim_core.catalog.spool import SpoolCatalog, ingest_spool
from biomech_sim_core.models import (
    Artifact,
    Blob,
    ContextOfUse,
    CredibilityEvidence,
    CredibilityFactor,
    FileFormat,
    ImageMeta,
    MeshMeta,
    ModelRisk,
    SegmentationMeta,
    Study,
)
from biomech_sim_core.storage import LocalBlobStore

from .conftest import GEOM


def test_spool_roundtrip_preserves_lineage(tmp_path, env):
    """Compute node writes JSON records; login node ingests them into the catalog."""
    store = LocalBlobStore(tmp_path / "blobs")
    spool = SpoolCatalog(tmp_path / "spool")
    study = Study(slug="kamiak", title="HPC run")
    tracker = Tracker(spool, store, study.id, environment=env, scratch_root=tmp_path)

    img = tmp_path / "ct.nrrd"
    img.write_bytes(b"ct")
    digest, size = store.put_file(img)
    ct = Artifact(
        study_id=study.id,
        name="ct",
        digest=digest,
        size_bytes=size,
        format=FileFormat.NRRD,
        metadata=ImageMeta(modality="CT", geometry=GEOM),
    )
    spool.add_primary_artifact(Blob(digest=digest, size_bytes=size), ct)

    with tracker.activity("seg", "segmentation") as act:
        act.use(ct, role="image")
        (act.workdir / "seg.nrrd").write_bytes(b"seg")
        seg = act.produce(
            act.workdir / "seg.nrrd",
            name="seg",
            format=FileFormat.NRRD,
            metadata=SegmentationMeta(geometry=GEOM, labels={1: "femur"}, method="automatic"),
        )
    with tracker.activity("mesh", "meshing") as act:
        act.use(seg, role="segmentation", materialize=False)
        (act.workdir / "m.vtu").write_bytes(b"mesh")
        mesh = act.produce(
            act.workdir / "m.vtu",
            name="mesh",
            format=FileFormat.VTU,
            metadata=MeshMeta(n_points=1, n_cells=1, cell_types=["tet4"]),
        )

    with pytest.raises(NotImplementedError):
        spool.upstream(mesh.id)  # write-only on compute nodes

    catalog = InMemoryCatalog()
    catalog.add_study(study)
    assert (
        ingest_spool(tmp_path / "spool", catalog) == 4
    )  # environment, primary artifact, 2 activities
    assert catalog.upstream(mesh.id) == {seg.id, ct.id}
    assert catalog.get_artifact(mesh.id) == mesh
    assert ingest_spool(tmp_path / "spool", catalog) == 0  # idempotent: files moved to done/


def test_head_neck_study_requires_review():
    with pytest.raises(ValidationError, match="re-identification"):
        Study(slug="tmj", title="TMJ", anatomical_regions=frozenset({"tmj"}))
    Study(
        slug="tmj",
        title="TMJ",
        anatomical_regions=frozenset({"tmj"}),
        facial_reidentification_reviewed=True,
    )
    Study(slug="hip", title="Hip", anatomical_regions=frozenset({"hip", "shoulder"}))


def test_credibility_records():
    cou = ContextOfUse(
        study_id=uuid4(),
        question_of_interest="Does implant X raise peak tibial cartilage pressure?",
        context_of_use="Patient-specific FE knee models under gait loading",
        quantities_of_interest=["peak_tibial_contact_pressure_MPa"],
        risk=ModelRisk(
            model_influence="medium",
            decision_consequence="high",
            risk_level=4,
            rationale="Model is primary evidence; bench tests supplement.",
        ),
    )
    ev = CredibilityEvidence(
        context_of_use_id=cou.id,
        factor=CredibilityFactor.DISCRETIZATION_ERROR,
        goal_gradation="c",
        rationale="Mesh convergence < 5% on QoI",
        activity_ids=[uuid4()],
    )
    assert CredibilityEvidence.model_validate_json(ev.model_dump_json()) == ev
    assert len(CredibilityFactor) == 13
