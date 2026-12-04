"""Provenance models following W3C PROV: Activity, Agent, plus the
SoftwareEnvironment an activity ran in and the WorkflowRun grouping activities.

PROV mapping
------------
  Entity            -> Artifact            (models/artifact.py)
  Activity          -> Activity
  Agent             -> Agent
  used              -> Usage               (activity_input table)
  wasGeneratedBy    -> Artifact.generated_by
  wasAssociatedWith -> Activity.agent_id
  (plan)            -> WorkflowRun.workflow_* + Activity.code_ref
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, JsonValue, computed_field

from .common import BioSimModel, Digest, canonical_json, digest_bytes, utcnow


class AgentKind(StrEnum):
    PERSON = "person"
    SOFTWARE = "software"  # a service/bot acting autonomously
    ORGANIZATION = "organization"


class Agent(BioSimModel):
    id: UUID = Field(default_factory=uuid4)
    kind: AgentKind
    name: str
    orcid: str | None = None
    #: Login / system username, used to map OS user -> Agent automatically.
    username: str | None = None


class GitState(BioSimModel):
    repo_url: str | None = None
    commit: str
    dirty: bool
    #: Digest of `git diff HEAD` when dirty, so uncommitted changes are at
    #: least fingerprinted (the diff itself can be stored as an artifact).
    diff_digest: Digest | None = None


class ToolVersion(BioSimModel):
    """An external executable the activity invoked (not a Python package)."""

    name: str  # "febio4", "knee_fast", "gmsh", "newton"
    version: str
    path: str | None = None
    #: Hash of the executable itself: exact identity even if the version string lies.
    digest: Digest | None = None


class SoftwareEnvironment(BioSimModel):
    """Content-addressed description of where code ran. Identical environments
    hash to the same id, so thousands of runs share one row."""

    python_version: str
    platform: str
    packages: dict[str, str]  # distribution name -> version
    tools: list[ToolVersion] = Field(default_factory=list)
    container_image: str | None = None  # e.g. "ghcr.io/lab/febio:4.8"
    container_digest: Digest | None = None  # immutable reference - preferred
    git: GitState | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def id(self) -> str:
        payload = self.model_dump(mode="json", exclude={"id"})
        return digest_bytes(canonical_json(payload))


class ActivityStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Usage(BioSimModel):
    """PROV `used`: an activity consumed an artifact in a named role."""

    artifact_id: UUID
    role: str  # "image", "segmentation", "model", "material_params", ...


class Activity(BioSimModel):
    id: UUID = Field(default_factory=uuid4)
    study_id: UUID
    name: str  # step name, e.g. "mesh_tibial_cartilage"
    activity_type: Literal[
        "ingest",
        "deidentification",
        "segmentation",
        "geometry",
        "meshing",
        "model_build",
        "simulation",
        "postprocess",
        "conversion",  # format conversion, e.g. xplt -> hdf5 -> vtkhdf
        "analysis",
        "qc",
        "verification",  # V&V40: code/calculation verification (e.g. mesh convergence)
        "validation",  # V&V40: comparison against a physical comparator
        "calibration",  # parameter identification against experimental data (not validation evidence)
        "other",
    ]
    workflow_run_id: UUID | None = None
    #: The subject it ran for (None: study level, or recorded before this field existed).
    #: Places runs without outputs (e.g. failed ones) under their subject.
    subject_id: UUID | None = None
    agent_id: UUID | None = None
    environment_id: str | None = None  # SoftwareEnvironment.id
    parameters: dict[str, JsonValue] = Field(default_factory=dict)
    inputs: list[Usage] = Field(default_factory=list)
    status: ActivityStatus = ActivityStatus.RUNNING
    started_at: datetime = Field(default_factory=utcnow)
    ended_at: datetime | None = None
    host: str | None = None
    #: e.g. "pkg.module:function" or Snakemake rule name
    code_ref: str | None = None
    error: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def parameters_digest(self) -> str:
        """Lets you find 'same step, same params' runs (caching / dedupe)."""
        return digest_bytes(canonical_json(self.parameters))


RunPurpose = Literal["production", "verification", "calibration", "validation", "exploratory"]
#: "failed": a step failed and the workflow stopped by itself; steps that finished count.
#: "aborted": it was stopped or killed; nothing it made counts (ADR-0019).
RunOutcome = Literal["completed", "failed", "aborted"]


class WorkflowRun(BioSimModel):
    """One invocation of a workflow (e.g. a Snakemake run) grouping activities."""

    id: UUID = Field(default_factory=uuid4)
    study_id: UUID
    engine: Literal["snakemake", "nextflow", "python", "manual", "other"]
    workflow_name: str
    workflow_version: str | None = None  # git tag/commit of the workflow repo
    started_at: datetime = Field(default_factory=utcnow)
    ended_at: datetime | None = None
    #: Path/URI of an exported RO-Crate for this run, once produced.
    ro_crate_uri: str | None = None
    #: Why the run was made (ADR-0015). None: recorded before the field existed.
    purpose: RunPurpose | None = None
    #: Why the run is a *draft* (ADR-0015), e.g. "uncommitted changes"; [] = a *record*
    #: run, whose outputs may be cited (releases, credibility evidence). None: recorded
    #: before ADR-0015, treated as a draft. See `run_standing`.
    draft_reasons: list[str] | None = None
    #: The run promised to record how it ended (ADR-0019), so no `outcome` means it is
    #: still running or was killed. False: recorded before that, its outcome is unknown.
    records_outcome: bool = False
    #: How it ended; applies to every activity and artifact of the run.
    outcome: RunOutcome | None = None
    outcome_note: str | None = None

    def ended(self, outcome: RunOutcome, ended_at: datetime, note: str | None = None) -> WorkflowRun:
        """This run with its ending. The first recorded ending stands."""
        if self.outcome is not None:
            return self
        return self.model_copy(update={"outcome": outcome, "ended_at": ended_at, "outcome_note": note})


LEGACY_DRAFT = "recorded before draft/record runs (ADR-0015)"


def run_standing(run: WorkflowRun | None) -> tuple[Literal["record", "draft"], list[str]]:
    """("record", []) or ("draft", reasons). A run without assessed reasons (older
    records) and work outside any workflow run are drafts; so is everything of an aborted
    or unfinished run (ADR-0019)."""
    if run is None:
        return "draft", ["not part of a workflow run"]
    if run.draft_reasons is None:
        reasons = [LEGACY_DRAFT]
        if (run.workflow_version or "").endswith("-dirty"):
            reasons.append("uncommitted changes")
        return "draft", reasons
    reasons = list(run.draft_reasons)
    if run.outcome == "aborted":
        reasons.insert(0, "aborted run")
    elif run.records_outcome and run.outcome is None:
        reasons.insert(0, "the run has not finished")
    return ("draft", reasons) if reasons else ("record", [])
