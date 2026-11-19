from __future__ import annotations

from pathlib import Path

import pytest

from biomech_sim_core.capture import Tracker
from biomech_sim_core.catalog import InMemoryCatalog
from biomech_sim_core.models import (
    Artifact,
    Blob,
    FileFormat,
    ImageGeometry,
    ImageMeta,
    SoftwareEnvironment,
    Study,
    Subject,
)
from biomech_sim_core.storage import LocalBlobStore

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
    tracker = Tracker(catalog, store, study.id, environment=env, scratch_root=tmp_path)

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
