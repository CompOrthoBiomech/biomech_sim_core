"""In-memory Catalog for tests, notebooks, and prototyping workflows."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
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
from ..models.common import digest_bytes


class InMemoryCatalog:
    def __init__(self) -> None:
        self.studies: dict[UUID, Study] = {}
        self.subjects: dict[UUID, Subject] = {}
        self.agents: dict[UUID, Agent] = {}
        self.environments: dict[str, SoftwareEnvironment] = {}
        self.workflow_runs: dict[UUID, WorkflowRun] = {}
        self.releases: dict[UUID, Release] = {}
        self.release_signatures: dict[UUID, list[ReleaseSignature]] = {}
        self.activities: dict[UUID, Activity] = {}
        self.blobs: dict[str, Blob] = {}
        self.artifacts: dict[UUID, Artifact] = {}
        self.tombstoned: set[UUID] = set()
        self.tombstone_reasons: dict[UUID, str] = {}

    # --- registry
    # Every workflow run re-sends its study and subjects: the first record stands
    # (its created_at is the study's), as in PostgresCatalog.
    def add_study(self, study: Study) -> None:
        self.studies.setdefault(study.id, study)

    def add_subject(self, subject: Subject) -> None:
        self.subjects.setdefault(subject.id, subject)

    def upsert_agent(self, agent: Agent) -> None:
        self.agents[agent.id] = agent

    def upsert_environment(self, env: SoftwareEnvironment) -> None:
        self.environments.setdefault(env.id, env)

    def add_workflow_run(self, run: WorkflowRun) -> None:
        self.workflow_runs[run.id] = run

    def end_workflow_run(self, run_id: UUID, outcome: RunOutcome, ended_at: datetime, note: str | None = None) -> None:
        self.workflow_runs[run_id] = self.workflow_runs[run_id].ended(outcome, ended_at, note)

    def add_release(self, release: Release) -> None:
        """Releases cite record artifacts only (ADR-0015; raises DraftCitationError)."""
        from .standing import check_citable

        check_citable(self, release.artifact_ids, upstream=release.pin_upstream)
        self.releases[release.id] = release

    def add_release_signature(self, signature: ReleaseSignature) -> None:
        """Append a signature (ADR-0016). Refused if the release is unknown, the
        signature is over a different manifest than the catalog's, or this key
        already signed the release."""
        from .signing import SignatureError, manifest_bytes

        release = self.releases[signature.release_id]  # KeyError: unknown release
        if digest_bytes(manifest_bytes(self, release)) != signature.manifest_digest:
            raise SignatureError(f"signature by {signature.signer} is not over release '{release.name}' as recorded")
        sigs = self.release_signatures.setdefault(release.id, [])
        if any(s.key_fingerprint == signature.key_fingerprint for s in sigs):
            raise ValueError(f"key {signature.key_fingerprint} already signed release '{release.name}'")
        sigs.append(signature)

    # --- provenance
    def record_activity(self, activity: Activity, blobs: Iterable[Blob], outputs: Iterable[Artifact]) -> None:
        outputs = list(outputs)
        for u in activity.inputs:
            if u.artifact_id not in self.artifacts:
                raise KeyError(f"input artifact {u.artifact_id} not in catalog")
        for a in outputs:
            if a.generated_by != activity.id:
                raise ValueError("output.generated_by must equal activity.id")
        self.activities[activity.id] = activity
        for b in blobs:
            self.blobs.setdefault(b.digest, b)
        for a in outputs:
            self.artifacts[a.id] = a

    def add_primary_artifact(self, blob: Blob, artifact: Artifact) -> None:
        self.blobs.setdefault(blob.digest, blob)
        self.artifacts[artifact.id] = artifact

    def tombstone(self, artifact_id: UUID, reason: str = "") -> None:
        if artifact_id not in self.artifacts:
            raise KeyError(f"artifact {artifact_id} not in catalog")
        self.tombstoned.add(artifact_id)
        self.tombstone_reasons[artifact_id] = reason

    # --- queries
    def get_artifact(self, artifact_id: UUID) -> Artifact:
        return self.artifacts[artifact_id]

    def get_activity(self, activity_id: UUID) -> Activity:
        return self.activities[activity_id]

    def upstream(self, artifact_id: UUID) -> set[UUID]:
        seen: set[UUID] = set()
        stack = [artifact_id]
        while stack:
            art = self.artifacts[stack.pop()]
            if art.generated_by is None:
                continue
            for u in self.activities[art.generated_by].inputs:
                if u.artifact_id not in seen:
                    seen.add(u.artifact_id)
                    stack.append(u.artifact_id)
        return seen

    def downstream(self, artifact_id: UUID) -> set[UUID]:
        consumers: dict[UUID, list[UUID]] = {}
        for act in self.activities.values():
            for u in act.inputs:
                consumers.setdefault(u.artifact_id, []).append(act.id)
        produced: dict[UUID, list[UUID]] = {}
        for a in self.artifacts.values():
            if a.generated_by is not None:
                produced.setdefault(a.generated_by, []).append(a.id)
        seen: set[UUID] = set()
        stack = [artifact_id]
        while stack:
            cur = stack.pop()
            for act_id in consumers.get(cur, []):
                for out in produced.get(act_id, []):
                    if out not in seen:
                        seen.add(out)
                        stack.append(out)
        return seen

    # --- GC support
    def live_digests(self) -> set[str]:
        return {a.digest for a in self.artifacts.values() if a.id not in self.tombstoned}

    def pinned_artifact_ids(self) -> set[UUID]:
        pinned: set[UUID] = set()
        for r in self.releases.values():
            pinned |= r.artifact_ids
            if r.pin_upstream:
                for aid in r.artifact_ids:
                    pinned |= self.upstream(aid)
        return pinned
