"""Artifacts (PROV Entities): immutable, content-addressed data products.

An Artifact is a *catalog record* pointing to a Blob (bytes in the blob store,
keyed by digest). Kind-specific metadata is a discriminated union stored as
JSONB in Postgres, so adding a new kind = adding a model here + a migration of
the `artifact_kind` enum. Nothing else in the schema changes.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from pydantic import Field, JsonValue, computed_field, model_validator

from .common import (
    BioSimModel,
    CoordinateFrame,
    Digest,
    FileFormat,
    PhiLevel,
    UnitSystem,
    utcnow,
)

# --- Kind-specific metadata ---------------------------------------------------


class ImageGeometry(BioSimModel):
    """ITK-style image geometry (matches SimpleITK.Image getters)."""

    size: tuple[int, ...]
    spacing: tuple[float, ...]
    origin: tuple[float, ...]
    direction: tuple[float, ...]  # row-major, len == dim*dim
    pixel_type: str  # e.g. "16-bit signed integer"
    frame: CoordinateFrame = CoordinateFrame()

    @model_validator(mode="after")
    def _check_dims(self) -> ImageGeometry:
        d = len(self.size)
        if not (len(self.spacing) == len(self.origin) == d and len(self.direction) == d * d):
            raise ValueError("size/spacing/origin/direction dimensionality mismatch")
        return self


class ImageMeta(BioSimModel):
    kind: Literal["image"] = "image"
    modality: Literal["CT", "MR", "US", "XR", "other"]
    geometry: ImageGeometry
    #: Salted hash of the DICOM SeriesInstanceUID - lets intake dedupe without
    #: storing the UID itself (UIDs can be quasi-identifiers).
    series_uid_hash: str | None = None
    defaced: bool = False


class SegmentationMeta(BioSimModel):
    kind: Literal["segmentation"] = "segmentation"
    geometry: ImageGeometry
    labels: dict[int, str]  # {1: "femur", 2: "tibia", 3: "femoral_cartilage", ...}
    method: Literal["manual", "semi_automatic", "automatic"]


class SurfaceMeta(BioSimModel):
    """Triangulated surfaces (STL/VTP)."""

    kind: Literal["surface"] = "surface"
    n_points: int
    n_cells: int
    frame: CoordinateFrame = CoordinateFrame()
    structure: str | None = None  # anatomical structure, e.g. "tibia"
    #: Head/neck surfaces can be face-recognisable -> treat as identifiable.
    contains_facial_surface: bool = False


class CadMeta(BioSimModel):
    kind: Literal["cad"] = "cad"
    length_unit: Literal["m", "mm", "in"] = "mm"
    description: str | None = None  # e.g. implant component, fixture


class MeshMeta(BioSimModel):
    """Volume meshes (VTU/XDMF/FEBio geometry)."""

    kind: Literal["mesh"] = "mesh"
    n_points: int
    #: All cells, of every dimension: a volume mesh's boundary facets count too.
    n_cells: int
    cell_types: list[str]  # e.g. ["tet4"], ["hex8", "quad4"]
    #: Cells by topological dimension, e.g. {3: 40944, 2: 22728}: hexahedra and their
    #: boundary quadrilaterals. 3 is what a solver calls elements. Empty if not recorded
    #: (meshes described before 2026-12-10).
    cells_by_dimension: dict[int, int] = Field(default_factory=dict)
    #: Distinct points used by the cells of each dimension, e.g. {3: all of a volume
    #: mesh's nodes, 2: those on its boundary}. Empty if not recorded.
    points_by_dimension: dict[int, int] = Field(default_factory=dict)
    frame: CoordinateFrame = CoordinateFrame()
    #: Summary stats, e.g. {"scaled_jacobian_min": 0.21, "scaled_jacobian_mean": 0.78}
    quality: dict[str, float] = Field(default_factory=dict)
    #: Structures kneemesh meshed at scaled lengths to reach its section's
    #: `min_scaled_jacobian` (kneemesh >= 0.2.8), with the factor, e.g.
    #: {"lateral_tibial_cartilage": 1.02}. Empty: every structure at its configured sizes.
    size_factors: dict[str, float] = Field(default_factory=dict)
    #: Structures in an assembled mesh, e.g. ["femur", "medial_meniscus", ...]
    structures: list[str] = Field(default_factory=list)
    #: Named sets (kneemesh: "<structure>_<set>", e.g. "lateral_meniscus_anterior_horn")
    node_sets: list[str] = Field(default_factory=list)
    surface_sets: list[str] = Field(default_factory=list)
    element_sets: list[str] = Field(default_factory=list)
    contains_facial_surface: bool = False


class SolverRef(BioSimModel):
    name: Literal["febio", "knee_fast", "newton", "other"]
    version: str


class ModelDefinitionMeta(BioSimModel):
    """A runnable simulation input (FEBio .feb, knee-sim config, Newton scene)."""

    kind: Literal["model_definition"] = "model_definition"
    solver: SolverRef
    units: UnitSystem = UnitSystem()
    analysis_type: str | None = None  # "quasi-static", "dynamic", ...
    #: Free-form, solver-specific summary (materials, n_steps, contact pairs ...)
    summary: dict[str, JsonValue] = Field(default_factory=dict)
    #: Of the meshes it was built from; None = not recorded, or they differ
    frame: CoordinateFrame | None = None
    contains_facial_surface: bool = False


class SimulationResultMeta(BioSimModel):
    kind: Literal["simulation_result"] = "simulation_result"
    solver: SolverRef
    units: UnitSystem = UnitSystem()
    converged: bool
    n_time_steps: int | None = None
    wallclock_s: float | None = None
    #: The model's (`ModelDefinitionMeta`): results contain its geometry
    frame: CoordinateFrame | None = None
    contains_facial_surface: bool = False


class TableMeta(BioSimModel):
    """Tabular data. If it is a snapshot of a Delta table, record uri+version so
    analyses are pinned to an exact table state (Delta time travel)."""

    kind: Literal["table"] = "table"
    n_rows: int
    columns: dict[str, str]  # name -> polars dtype string
    delta_table_uri: str | None = None
    delta_version: int | None = None


class LogMeta(BioSimModel):
    kind: Literal["log"] = "log"
    stream: Literal["stdout", "stderr", "combined", "solver"] = "combined"


class ExperimentMeta(BioSimModel):
    """Measured data from an experiment, e.g. a robotic joint test (ADR-0022).

    `time_series`: one trial's channels over time (Parquet; `columns` gives each
    channel's unit). `setup`: what the trials need to be interpreted - probed points,
    sensor transforms, registration markers (JSON)."""

    kind: Literal["experiment"] = "experiment"
    content: Literal["time_series", "setup"]
    apparatus: str  # e.g. "simVITRO (Cleveland Clinic)"
    specimen: str  # the source's specimen id, e.g. "oks003"
    trial: str | None = None  # the source's trial name, e.g. "014_AllLaxity 90deg"
    #: e.g. "laxity", "combined_loads", "passive_flexion", "preconditioning"
    condition: str | None = None
    flexion_deg: float | None = None  # nominal flexion angle of the trial
    n_rows: int | None = None
    #: channel -> unit ("mm", "deg", "N", "N mm", "s", "1")
    columns: dict[str, str] = Field(default_factory=dict)
    frame: CoordinateFrame | None = None
    description: str | None = None


class GenericMeta(BioSimModel):
    """Escape hatch. Prefer adding a proper kind once a pattern repeats."""

    kind: Literal["other"] = "other"
    description: str
    extra: dict[str, JsonValue] = Field(default_factory=dict)


ArtifactMetadata = Annotated[
    ImageMeta
    | SegmentationMeta
    | SurfaceMeta
    | CadMeta
    | MeshMeta
    | ModelDefinitionMeta
    | SimulationResultMeta
    | TableMeta
    | LogMeta
    | ExperimentMeta
    | GenericMeta,
    Field(discriminator="kind"),
]

#: Kinds whose content can re-identify a person even without DICOM headers.
POTENTIALLY_IDENTIFYING_KINDS = {"image", "segmentation", "surface", "mesh"}


# --- Blob & Artifact ------------------------------------------------------------


class Blob(BioSimModel):
    """Raw bytes in the blob store. One blob may back many artifacts."""

    digest: Digest
    size_bytes: int = Field(ge=0)
    created_at: datetime = Field(default_factory=utcnow)


class Artifact(BioSimModel):
    id: UUID = Field(default_factory=uuid4)
    study_id: UUID
    subject_id: UUID | None = None  # None for population-level artifacts
    name: str  # human-readable, e.g. "tibia_cartilage_mesh"
    digest: Digest
    size_bytes: int = Field(ge=0)
    format: FileFormat
    #: Original file suffix(es), e.g. ".nii.gz", ".nrrd"; used when materialising so
    #: tools that dispatch on extension (SimpleITK, VTK, kneemesh) read it correctly.
    suffix: str | None = None
    phi_level: PhiLevel = PhiLevel.DEIDENTIFIED
    metadata: ArtifactMetadata
    #: PROV wasGeneratedBy. None only for ingested/primary data.
    generated_by: UUID | None = None
    created_at: datetime = Field(default_factory=utcnow)
    labels: dict[str, str] = Field(default_factory=dict)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def kind(self) -> str:
        return self.metadata.kind

    @model_validator(mode="after")
    def _no_phi_in_research_catalog(self) -> Artifact:
        if self.phi_level is PhiLevel.IDENTIFIED:
            raise ValueError("IDENTIFIED data must not be registered in the research catalog; de-identify in the intake zone first.")
        return self

    def as_row(self) -> dict[str, Any]:
        """Flatten for the `artifact` table (metadata -> JSONB)."""
        row = self.model_dump(mode="json")
        row["kind"] = self.kind
        return row
