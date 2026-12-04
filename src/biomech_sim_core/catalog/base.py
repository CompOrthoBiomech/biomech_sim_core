"""Catalog interface: the metadata + lineage store (Postgres in production).

The catalog is the single source of truth for *what exists and how it was
made*. Code lives in git; bytes live in the BlobStore; nothing else is
authoritative. There are no pointer files to keep in sync (cf. DVC .dvc files).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Protocol
from uuid import UUID

from ..models import (
    Activity,
    Agent,
    Artifact,
    Blob,
    Release,
    ReleaseSignature,
    RunOutcome,
    SoftwareEnvironment,
    Study,
    Subject,
    WorkflowRun,
)


class CatalogWriter(Protocol):
    """Append-only write side: everything a pipeline (Tracker / WorkflowContext) needs.

    Satisfied by the full catalogs *and* by the write-only `SpoolCatalog` used on
    compute nodes without DB access (ADR-0008).
    """

    # --- registry
    def add_study(self, study: Study) -> None: ...
    def add_subject(self, subject: Subject) -> None: ...
    def upsert_agent(self, agent: Agent) -> None: ...
    def upsert_environment(self, env: SoftwareEnvironment) -> None: ...
    def add_workflow_run(self, run: WorkflowRun) -> None: ...
    def end_workflow_run(self, run_id: UUID, outcome: RunOutcome, ended_at: datetime, note: str | None = None) -> None:
        """Record how a run ended (ADR-0019), once: the first ending stands.
        Raises KeyError for an unknown run."""
        ...

    # --- provenance
    def record_activity(self, activity: Activity, blobs: Iterable[Blob], outputs: Iterable[Artifact]) -> None:
        """Atomically write an activity, its usages, new blobs, and outputs."""
        ...

    def add_primary_artifact(self, blob: Blob, artifact: Artifact) -> None:
        """Register ingested data with no generating activity (generated_by=None).
        Prefer modelling ingest as an Activity so the source is captured."""
        ...

    def tombstone(self, artifact_id: UUID, reason: str) -> None:
        """Discard an artifact: its record and lineage stay, GC may evict its bytes
        (an admin action; Postgres: set artifact.deleted_at, write an audit_event).
        Raises KeyError for an unknown artifact."""
        ...


class Catalog(CatalogWriter, Protocol):
    """Full catalog: writes plus releases, queries and GC support."""

    def add_release(self, release: Release) -> None: ...
    def add_release_signature(self, signature: ReleaseSignature) -> None:
        """Append-only (ADR-0016); refuses a signature over a different manifest."""
        ...

    # --- queries
    def get_artifact(self, artifact_id: UUID) -> Artifact: ...
    def get_activity(self, activity_id: UUID) -> Activity: ...
    def upstream(self, artifact_id: UUID) -> set[UUID]: ...
    def downstream(self, artifact_id: UUID) -> set[UUID]: ...

    # --- GC support
    def live_digests(self) -> set[str]:
        """Digests referenced by any non-tombstoned artifact."""
        ...

    def pinned_artifact_ids(self) -> set[UUID]:
        """Release members (+ their upstream when pin_upstream)."""
        ...
