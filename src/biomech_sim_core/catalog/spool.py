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
from uuid import UUID, uuid4

from pydantic import Field

from ..models import (
    Activity,
    Agent,
    Artifact,
    Blob,
    RunOutcome,
    SoftwareEnvironment,
    Study,
    Subject,
    WorkflowRun,
)
from ..models.common import BioSimModel
from .base import Catalog


class StudyRecord(BioSimModel):
    type: Literal["study"] = "study"
    study: Study


class SubjectRecord(BioSimModel):
    type: Literal["subject"] = "subject"
    subject: Subject


class AgentRecord(BioSimModel):
    type: Literal["agent"] = "agent"
    agent: Agent


class EnvironmentRecord(BioSimModel):
    type: Literal["environment"] = "environment"
    environment: SoftwareEnvironment


class WorkflowRunRecord(BioSimModel):
    type: Literal["workflow_run"] = "workflow_run"
    workflow_run: WorkflowRun


class WorkflowRunEndRecord(BioSimModel):
    """How a run ended (ADR-0019); covers everything the run made."""

    type: Literal["workflow_run_end"] = "workflow_run_end"
    run_id: UUID
    outcome: RunOutcome
    ended_at: datetime
    note: str | None = None


class ActivityRecord(BioSimModel):
    type: Literal["activity"] = "activity"
    activity: Activity
    blobs: list[Blob]
    outputs: list[Artifact]


class PrimaryArtifactRecord(BioSimModel):
    type: Literal["primary_artifact"] = "primary_artifact"
    blob: Blob
    artifact: Artifact


class TombstoneRecord(BioSimModel):
    """An artifact is discarded (e.g. a superseded troubleshooting run): its catalog
    record and lineage stay, and GC may evict its bytes."""

    type: Literal["tombstone"] = "tombstone"
    artifact_id: UUID
    reason: str
    tombstoned_at: datetime
    by: str | None = None  # username


SpoolRecord = Annotated[
    StudyRecord
    | SubjectRecord
    | AgentRecord
    | EnvironmentRecord
    | WorkflowRunRecord
    | WorkflowRunEndRecord
    | ActivityRecord
    | PrimaryArtifactRecord
    | TombstoneRecord,
    Field(discriminator="type"),
]


class _Envelope(BioSimModel):
    record: SpoolRecord


class SpoolCatalog:
    """Write-only catalog (a `CatalogWriter`) that serialises records to a spool directory."""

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

    # --- write side used by Tracker / workflow context
    def add_study(self, study: Study) -> None:
        self._write(StudyRecord(study=study))

    def add_subject(self, subject: Subject) -> None:
        self._write(SubjectRecord(subject=subject))

    def upsert_agent(self, agent: Agent) -> None:
        self._write(AgentRecord(agent=agent))

    def upsert_environment(self, env: SoftwareEnvironment) -> None:
        self._write(EnvironmentRecord(environment=env))

    def add_workflow_run(self, run: WorkflowRun) -> None:
        self._write(WorkflowRunRecord(workflow_run=run))

    def end_workflow_run(self, run_id: UUID, outcome: RunOutcome, ended_at: datetime, note: str | None = None) -> None:
        self._write(WorkflowRunEndRecord(run_id=run_id, outcome=outcome, ended_at=ended_at, note=note))

    def record_activity(self, activity: Activity, blobs: Iterable[Blob], outputs: Iterable[Artifact]) -> None:
        self._write(ActivityRecord(activity=activity, blobs=list(blobs), outputs=list(outputs)))

    def add_primary_artifact(self, blob: Blob, artifact: Artifact) -> None:
        self._write(PrimaryArtifactRecord(blob=blob, artifact=artifact))

    def tombstone(self, artifact_id: UUID, reason: str) -> None:
        import getpass

        self._write(TombstoneRecord(artifact_id=artifact_id, reason=reason, tombstoned_at=datetime.now(UTC), by=getpass.getuser()))

    # --- everything else is unavailable on a compute node
    def __getattr__(self, name: str):
        raise NotImplementedError(f"SpoolCatalog is write-only; '{name}' must run against the real catalog.")


def _apply(rec: SpoolRecord, catalog: Catalog) -> None:
    match rec:
        case StudyRecord():
            catalog.add_study(rec.study)
        case SubjectRecord():
            catalog.add_subject(rec.subject)
        case AgentRecord():
            catalog.upsert_agent(rec.agent)
        case EnvironmentRecord():
            catalog.upsert_environment(rec.environment)
        case WorkflowRunRecord():
            catalog.add_workflow_run(rec.workflow_run)
        case WorkflowRunEndRecord():
            catalog.end_workflow_run(rec.run_id, rec.outcome, rec.ended_at, rec.note)
        case ActivityRecord():
            catalog.record_activity(rec.activity, rec.blobs, rec.outputs)
        case PrimaryArtifactRecord():
            catalog.add_primary_artifact(rec.blob, rec.artifact)
        case TombstoneRecord():
            catalog.tombstone(rec.artifact_id, rec.reason)


def ingest_spool(spool_dir: Path | str, catalog: Catalog, *, move: bool = True) -> int:
    """Replay spooled records into `catalog`. Returns the number ingested.

    Records are applied in filename (timestamp) order. An activity whose inputs are
    not in the catalog yet (e.g. small clock skew between Slurm nodes) is deferred
    and retried after the others; files that still fail stay in the spool.
    With `move=False` files are left in place (read-only inspection).
    """
    spool_dir = Path(spool_dir)
    done = spool_dir / "done"
    if move:
        done.mkdir(exist_ok=True)
    pending = sorted(spool_dir.glob("*.json"))
    n = 0
    while pending:
        deferred: list[Path] = []
        for path in pending:
            rec = _Envelope.model_validate_json(path.read_bytes()).record
            try:
                _apply(rec, catalog)
            except KeyError:
                deferred.append(path)
                continue
            if move:
                shutil.move(path, done / path.name)
            n += 1
        if len(deferred) == len(pending):
            break  # no progress; leave remaining files for a later ingest
        pending = deferred
    return n


def _show(spool_dir: Path) -> None:
    """Load a spool into memory (without moving files) and print a summary."""
    from .memory import InMemoryCatalog

    cat = InMemoryCatalog()
    n = ingest_spool(spool_dir, cat, move=False)
    print(f"{n} records, {len(cat.activities)} activities, {len(cat.artifacts)} artifacts")
    for act in sorted(cat.activities.values(), key=lambda a: a.started_at):
        outs = [a.name for a in cat.artifacts.values() if a.generated_by == act.id]
        dur = (act.ended_at - act.started_at).total_seconds() if act.ended_at else float("nan")
        print(f"  {act.started_at:%H:%M:%S} {act.status.value:9} {act.name:24} {dur:7.1f}s -> {outs}")
        if act.error:
            print(f"      error: {act.error}")
    consumed = {u.artifact_id for a in cat.activities.values() for u in a.inputs}
    for art in cat.artifacts.values():
        if art.id not in consumed:
            chain = sorted(cat.artifacts[i].name for i in cat.upstream(art.id))
            print(f"  final: {art.name} <- {chain}")


def _ingest(spool_dir: Path, database_url: str | None, keep: bool) -> None:
    """Replay a spool into PostgreSQL (ADR-0001, ADR-0008)."""
    from ..config import Settings
    from .postgres import PostgresCatalog

    url = database_url or (s.get_secret_value() if (s := Settings().database_url) else None)
    if not url:
        raise SystemExit("no database: pass --database-url or set BIOMECH_SIM_DATABASE_URL")
    catalog = PostgresCatalog(url)
    n = 0
    for d in (spool_dir / "done", spool_dir):  # records ingested elsewhere before, then pending
        if d.is_dir():
            n += ingest_spool(d, catalog, move=not keep and d == spool_dir)
    left = sorted(spool_dir.glob("*.json"))
    print(f"{n} records ingested from {spool_dir}" + (f"; {len(left)} left in the spool (inputs missing)" if left and not keep else ""))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Inspect or ingest a provenance spool.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show", help="summarise without moving files").add_argument("spool_dir", type=Path)
    ing = sub.add_parser("ingest", help="replay into PostgreSQL; ingested files move to done/ (re-ingest is harmless)")
    ing.add_argument("spool_dir", type=Path)
    ing.add_argument("--database-url", help="postgresql://... (default: BIOMECH_SIM_DATABASE_URL)")
    ing.add_argument("--keep", action="store_true", help="leave the files where they are")
    args = parser.parse_args()
    if args.cmd == "ingest":
        _ingest(args.spool_dir, args.database_url, args.keep)
    else:
        _show(args.spool_dir)


__all__ = ["SpoolCatalog", "TombstoneRecord", "ingest_spool"]
