from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import ValidationError

from biomech_sim_core.models import (
    Activity,
    Artifact,
    FileFormat,
    ImageGeometry,
    MeshMeta,
    PhiLevel,
    SoftwareEnvironment,
)

DIGEST = "sha256:" + "0" * 64


def test_identified_data_rejected():
    with pytest.raises(ValidationError, match="IDENTIFIED"):
        Artifact(
            study_id=uuid4(),
            name="x",
            digest=DIGEST,
            size_bytes=1,
            format=FileFormat.VTU,
            phi_level=PhiLevel.IDENTIFIED,
            metadata=MeshMeta(n_points=1, n_cells=1, cell_types=["tet4"]),
        )


def test_metadata_discriminator_roundtrip():
    # Validate from raw data (as read from JSON/DB) so the `kind` discriminator is exercised.
    a = Artifact.model_validate(
        {
            "study_id": uuid4(),
            "name": "mesh",
            "digest": DIGEST,
            "size_bytes": 1,
            "format": FileFormat.VTU,
            "metadata": {"kind": "mesh", "n_points": 10, "n_cells": 3, "cell_types": ["tet4"]},
        }
    )
    assert isinstance(a.metadata, MeshMeta)
    assert a.kind == "mesh"
    again = Artifact.model_validate_json(a.model_dump_json())
    assert again == a


def test_bad_digest_rejected():
    with pytest.raises(ValidationError):
        Artifact(
            study_id=uuid4(),
            name="x",
            digest="md5:abc",
            size_bytes=1,
            format=FileFormat.VTU,
            metadata=MeshMeta(n_points=1, n_cells=1, cell_types=["tet4"]),
        )


def test_image_geometry_dimension_check():
    with pytest.raises(ValidationError, match="dimensionality"):
        ImageGeometry(size=(4, 4, 4), spacing=(1, 1), origin=(0, 0, 0), direction=(1,) * 9, pixel_type="u8")


def test_environment_is_content_addressed():
    a = SoftwareEnvironment(python_version="3.12", platform="p", packages={"vtk": "9.4"})
    b = SoftwareEnvironment(python_version="3.12", platform="p", packages={"vtk": "9.4"})
    c = SoftwareEnvironment(python_version="3.12", platform="p", packages={"vtk": "9.5"})
    assert a.id == b.id != c.id
    assert SoftwareEnvironment.model_validate_json(a.model_dump_json()) == a


@pytest.mark.parametrize("activity_type", ["verification", "validation", "calibration"])
def test_vv_and_calibration_activity_types(activity_type):
    assert Activity(study_id=uuid4(), name="x", activity_type=activity_type).activity_type == activity_type
    with pytest.raises(ValidationError):
        Activity(study_id=uuid4(), name="x", activity_type="fitting")  # pyright: ignore[reportArgumentType]  # invalid on purpose
