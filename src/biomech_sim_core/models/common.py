"""Shared types, enums, and the base model used by every domain model."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

# --- Primitive types --------------------------------------------------------

#: Content digest with an algorithm prefix so we can migrate algorithms later.
Digest = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]

#: Short, URL/path-safe identifier (study slugs, pseudonyms, names).
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_\-.]{0,127}$")]


def utcnow() -> datetime:
    return datetime.now(UTC)


def canonical_json(obj: Any) -> bytes:
    """Deterministic JSON encoding used for hashing parameters/environments."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()


def digest_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class BioSimModel(BaseModel):
    """Base for all domain models: immutable, strict about unknown fields."""

    model_config = ConfigDict(frozen=True, extra="forbid", validate_default=True)

    @model_validator(mode="before")
    @classmethod
    def _drop_computed_fields(cls, data: Any) -> Any:
        """Computed fields (e.g. Artifact.kind, SoftwareEnvironment.id) are emitted by
        model_dump; accept them back on load and recompute, so dump->load round-trips."""
        computed = cls.model_computed_fields
        if computed and isinstance(data, dict):
            return {k: v for k, v in data.items() if k not in computed}
        return data


# --- Enums ------------------------------------------------------------------


class PhiLevel(StrEnum):
    """Privacy classification. The research catalog must never hold IDENTIFIED."""

    IDENTIFIED = "identified"  # PHI - lives only in the restricted intake zone
    LIMITED = "limited"  # HIPAA limited data set - still PHI, requires DUA
    DEIDENTIFIED = "deidentified"  # Safe Harbor or Expert Determination
    SYNTHETIC = "synthetic"  # phantoms, generated geometry, no human source


class FileFormat(StrEnum):
    NRRD = "nrrd"
    NIFTI = "nifti"
    DICOM = "dicom"
    MHA = "mha"
    VTP = "vtp"
    VTU = "vtu"
    VTK_LEGACY = "vtk"
    STL = "stl"
    STEP = "step"
    BREP = "brep"  # OpenCASCADE B-rep (kneemesh-brep output)
    GMSH = "msh"
    VTKHDF = "vtkhdf"  # VTK HDF (multiblock; kneemesh assembled meshes)
    HDF5 = "hdf5"  # generic HDF5, incl. pyfebio xplt->hdf5 output
    XDMF = "xdmf"
    PARQUET = "parquet"
    FEBIO_FEB = "feb"
    FEBIO_XPLT = "xplt"
    JSON = "json"
    YAML = "yaml"
    TEXT = "text"
    OTHER = "other"


class LengthUnit(StrEnum):
    M = "m"
    MM = "mm"


class UnitSystem(BioSimModel):
    """A consistent unit system. FEBio and most FE codes are unit-agnostic, so the
    chosen system MUST be recorded explicitly on models and results."""

    length: LengthUnit = LengthUnit.MM
    force: Literal["N", "kN"] = "N"
    time: Literal["s", "ms"] = "s"
    mass: Literal["kg", "tonne", "g"] = "tonne"  # mm-N-s-tonne is consistent
    pressure: Literal["Pa", "MPa", "kPa"] = "MPa"


class CoordinateFrame(BioSimModel):
    """Which frame spatial data is expressed in. ITK/NRRD default to LPS; VTK and
    many tools are frame-agnostic, so this must be stated, not assumed."""

    name: str = "scanner"  # e.g. "scanner", "femur_anatomical", "tibia_JCS"
    convention: Literal["LPS", "RAS", "anatomical", "other"] = "LPS"
    length_unit: LengthUnit = LengthUnit.MM
