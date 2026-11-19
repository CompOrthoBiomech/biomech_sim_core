"""Spool-and-sync catalog for compute nodes that cannot reach PostgreSQL (ADR-0008).

On the compute node, `SpoolCatalog` is a *write-only* Catalog: every record the
Tracker would send to Postgres is written instead as one JSON file (validated
pydantic models) into a spool directory on shared storage (e.g. Kamiak
/data/lab/<lab>/biomech_sim/spool). Later, `ingest_spool()` - run from the login
node, the lab server, or a cron job - replays the records into the real
catalog and moves each file to `done/`.

Safety:
  * Files are written to a temp name then atomically renamed: ingest never sees
    half-written records.
  * Filenames start with a UTC timestamp, so producers are ingested before the
    activities that consumed their outputs.
  * Blobs are already in the blob store (bytes-before-rows still holds).
  * Ingest is idempotent per file: a file is moved to done/ only after success.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field

from ..models import Activity, Artifact, Blob, SoftwareEnvironment, WorkflowRun
from ..models.common import BioSimModel
from .base import Catalog


class EnvironmentRecord(BioSimModel):
    type: Literal["environment"] = "environment"
    environment: SoftwareEnvironment


class WorkflowRunRecord(BioSimModel):
    type: Literal["workflow_run"] = "workflow_run"
    workflow_run: WorkflowRun


class ActivityRecord(BioSimModel):
    type: Literal["activity"] = "activity"
    activity: Activity
    blobs: list[Blob]
    outputs: list[Artifact]


class PrimaryArtifactRecord(BioSimModel):
    type: Literal["primary_artifact"] = "primary_artifact"
    blob: Blob
    artifact: Artifact


SpoolRecord = Annotated[
    EnvironmentRecord | WorkflowRunRecord | ActivityRecord | PrimaryArtifactRecord,
    Field(discriminator="type"),
]


class _Envelope(BioSimModel):
    record: SpoolRecord


class SpoolCatalog:
    """Write-only Catalog that serialises records to a spool directory."""

    def __init__(self, spool_dir: Path | str) -> None:
        self.spool_dir = Path(spool_dir)
        (self.spool_dir / "tmp").mkdir(parents=True, exist_ok=True)

    def _write(self, record: SpoolRecord) -> Path:
        ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
        dest = self.spool_dir / f"{ts}-{record.type}-{uuid4().hex[:8]}.json"
        fd, tmp = tempfile.mkstemp(dir=self.spool_dir / "tmp", suffix=".json")
        with os.fdopen(fd, "w") as f:
            f.write(_Envelope(record=record).model_dump_json())
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dest)
        return dest

    # --- write side used by Tracker
    def upsert_environment(self, env: SoftwareEnvironment) -> None:
        self._write(EnvironmentRecord(environment=env))

    def add_workflow_run(self, run: WorkflowRun) -> None:
        self._write(WorkflowRunRecord(workflow_run=run))

    def record_activity(
        self, activity: Activity, blobs: Iterable[Blob], outputs: Iterable[Artifact]
    ) -> None:
        self._write(ActivityRecord(activity=activity, blobs=list(blobs), outputs=list(outputs)))

    def add_primary_artifact(self, blob: Blob, artifact: Artifact) -> None:
        self._write(PrimaryArtifactRecord(blob=blob, artifact=artifact))

    # --- everything else is unavailable on a compute node
    def __getattr__(self, name: str):
        raise NotImplementedError(
            f"SpoolCatalog is write-only; '{name}' must run against the real catalog."
        )


def ingest_spool(spool_dir: Path | str, catalog: Catalog) -> int:
    """Replay spooled records into `catalog`. Returns the number ingested."""
    spool_dir = Path(spool_dir)
    done = spool_dir / "done"
    done.mkdir(exist_ok=True)
    n = 0
    for path in sorted(spool_dir.glob("*.json")):
        rec = _Envelope.model_validate_json(path.read_bytes()).record
        match rec:
            case EnvironmentRecord():
                catalog.upsert_environment(rec.environment)
            case WorkflowRunRecord():
                catalog.add_workflow_run(rec.workflow_run)
            case ActivityRecord():
                catalog.record_activity(rec.activity, rec.blobs, rec.outputs)
            case PrimaryArtifactRecord():
                catalog.add_primary_artifact(rec.blob, rec.artifact)
        shutil.move(path, done / path.name)
        n += 1
    return n


__all__ = ["SpoolCatalog", "ingest_spool"]
