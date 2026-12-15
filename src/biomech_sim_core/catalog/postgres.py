"""PostgreSQL Catalog (ADR-0001), on psycopg 3 and `schema.sql`.

Pipelines never write here directly: they write a spool (`SpoolCatalog`, ADR-0008),
and `ingest_spool` replays it into this catalog, from any machine that reaches the
database (`python -m biomech_sim_core.catalog.spool ingest <spool> [--database-url]`).

* Writes are idempotent (ON CONFLICT DO NOTHING on ids): spooled records may be
  re-ingested, and study/subject/agent records repeat on every workflow run. Agents
  are upserted (last wins), as in `InMemoryCatalog`.
* `record_activity` is one transaction: blobs, the activity, its inputs (in order,
  `activity_input.position`), then its outputs. A missing input artifact raises
  KeyError, so `ingest_spool` defers the record and retries it after the others.
* `end_workflow_run` keeps the first ending (ADR-0019).
* `tombstone` sets `artifact.deleted_at` once and writes an `audit_event` with the reason.
* Reads that need the whole graph - releases (`check_citable`, ADR-0015), signatures
  (`release_manifest`, ADR-0016), GC - run on `snapshot()`, an `InMemoryCatalog` of
  the rows, so both catalogs share one implementation of those rules. Lineage
  (`upstream`/`downstream`) uses the schema's recursive SQL functions.
* Sessions run in UTC, so timestamps read back serialise exactly as written (release
  manifests hash the same from either catalog).

Not yet: separate DB roles (`bms_writer`, `bms_reader`, `bms_admin`; only admin may
tombstone), migrations (Alembic), credibility evidence, and SQL search for the
dashboard (`catalog.browse` works on a snapshot).
"""

from __future__ import annotations

from collections.abc import Generator, Iterable
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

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
from .memory import InMemoryCatalog

SCHEMA = Path(__file__).with_name("schema.sql")


def _json(model: Any, **kw: Any) -> dict[str, Any]:
    return model.model_dump(mode="json", **kw)


class PostgresCatalog:
    """The full Catalog on a PostgreSQL database with `schema.sql` applied."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    @contextmanager
    def _tx(self) -> Generator[psycopg.Cursor[DictRow]]:
        """One transaction: committed on success, rolled back on any error."""
        with psycopg.connect(self.dsn, options="-c TimeZone=UTC") as conn, conn.cursor(row_factory=dict_row) as cur:
            yield cur

    def create_schema(self) -> None:
        """Apply `schema.sql` to an empty database (docker compose does this itself)."""
        with self._tx() as cur:
            cur.execute(SCHEMA.read_bytes())

    # --- registry
    def add_study(self, study: Study) -> None:
        s = _json(study)
        with self._tx() as cur:
            cur.execute(
                """INSERT INTO study (id, slug, title, irb_protocol, max_phi_level, anatomical_regions,
                       facial_reidentification_reviewed, agreements, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
                (study.id, s["slug"], s["title"], s["irb_protocol"], s["max_phi_level"], sorted(s["anatomical_regions"]),
                 s["facial_reidentification_reviewed"], s["agreements"], study.created_at),
            )  # fmt: skip

    def add_subject(self, subject: Subject) -> None:
        with self._tx() as cur:
            cur.execute(
                """INSERT INTO subject (id, study_id, pseudonym, source, attributes)
                   VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                (subject.id, subject.study_id, subject.pseudonym, subject.source, Jsonb(_json(subject)["attributes"])),
            )

    def upsert_agent(self, agent: Agent) -> None:
        with self._tx() as cur:
            cur.execute(
                """INSERT INTO agent (id, kind, name, orcid, username) VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET kind = EXCLUDED.kind, name = EXCLUDED.name,
                       orcid = EXCLUDED.orcid, username = EXCLUDED.username""",
                (agent.id, agent.kind.value, agent.name, agent.orcid, agent.username),
            )

    def upsert_environment(self, env: SoftwareEnvironment) -> None:
        e = _json(env)
        with self._tx() as cur:
            cur.execute(
                """INSERT INTO software_environment (id, python_version, platform, packages, tools,
                       container_image, container_digest, git)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
                (env.id, e["python_version"], e["platform"], Jsonb(e["packages"]), Jsonb(e["tools"]),
                 e["container_image"], e["container_digest"], None if e["git"] is None else Jsonb(e["git"])),
            )  # fmt: skip

    def add_workflow_run(self, run: WorkflowRun) -> None:
        with self._tx() as cur:
            cur.execute(
                """INSERT INTO workflow_run (id, study_id, engine, workflow_name, workflow_version, started_at,
                       ended_at, ro_crate_uri, purpose, draft_reasons, records_outcome, outcome, outcome_note)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
                (run.id, run.study_id, run.engine, run.workflow_name, run.workflow_version, run.started_at,
                 run.ended_at, run.ro_crate_uri, run.purpose, run.draft_reasons, run.records_outcome,
                 run.outcome, run.outcome_note),
            )  # fmt: skip

    def end_workflow_run(self, run_id: UUID, outcome: RunOutcome, ended_at: datetime, note: str | None = None) -> None:
        with self._tx() as cur:
            cur.execute(
                """UPDATE workflow_run SET outcome = %s, ended_at = %s, outcome_note = %s
                   WHERE id = %s AND outcome IS NULL""",
                (outcome, ended_at, note, run_id),
            )
            if cur.rowcount == 0:
                cur.execute("SELECT 1 FROM workflow_run WHERE id = %s", (run_id,))
                if cur.fetchone() is None:
                    raise KeyError(f"workflow run {run_id} not in catalog")

    # --- provenance
    @staticmethod
    def _insert_blob(cur: psycopg.Cursor[DictRow], blob: Blob) -> None:
        cur.execute(
            "INSERT INTO blob (digest, size_bytes, created_at) VALUES (%s, %s, %s) ON CONFLICT (digest) DO NOTHING",
            (blob.digest, blob.size_bytes, blob.created_at),
        )

    @staticmethod
    def _insert_artifact(cur: psycopg.Cursor[DictRow], art: Artifact) -> None:
        r = art.as_row()
        cur.execute(
            """INSERT INTO artifact (id, study_id, subject_id, name, kind, digest, size_bytes, format, suffix,
                   phi_level, metadata, generated_by, labels, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
            (art.id, art.study_id, art.subject_id, art.name, r["kind"], art.digest, art.size_bytes, r["format"],
             art.suffix, r["phi_level"], Jsonb(r["metadata"]), art.generated_by, Jsonb(r["labels"]), art.created_at),
        )  # fmt: skip

    def record_activity(self, activity: Activity, blobs: Iterable[Blob], outputs: Iterable[Artifact]) -> None:
        outputs = list(outputs)
        for a in outputs:
            if a.generated_by != activity.id:
                raise ValueError("output.generated_by must equal activity.id")
        with self._tx() as cur:
            if inputs := {u.artifact_id for u in activity.inputs}:
                cur.execute("SELECT id FROM artifact WHERE id = ANY(%s)", (list(inputs),))
                if missing := inputs - {r["id"] for r in cur.fetchall()}:
                    raise KeyError(f"input artifact(s) {sorted(map(str, missing))} not in catalog")
            for b in blobs:
                self._insert_blob(cur, b)
            p = _json(activity)
            cur.execute(
                """INSERT INTO activity (id, study_id, name, activity_type, workflow_run_id, subject_id, agent_id,
                       environment_id, parameters, parameters_digest, status, started_at, ended_at, host, code_ref, error)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO NOTHING RETURNING id""",
                (activity.id, activity.study_id, activity.name, activity.activity_type, activity.workflow_run_id,
                 activity.subject_id, activity.agent_id, activity.environment_id, Jsonb(p["parameters"]),
                 activity.parameters_digest, activity.status.value, activity.started_at, activity.ended_at,
                 activity.host, activity.code_ref, activity.error),
            )  # fmt: skip
            if cur.fetchone() is not None:  # new: its inputs too (a re-ingest adds nothing)
                cur.executemany(
                    "INSERT INTO activity_input (activity_id, position, artifact_id, role) VALUES (%s, %s, %s, %s)",
                    [(activity.id, i, u.artifact_id, u.role) for i, u in enumerate(activity.inputs)],
                )
            for a in outputs:
                self._insert_artifact(cur, a)

    def add_primary_artifact(self, blob: Blob, artifact: Artifact) -> None:
        with self._tx() as cur:
            self._insert_blob(cur, blob)
            self._insert_artifact(cur, artifact)

    def tombstone(self, artifact_id: UUID, reason: str = "") -> None:
        with self._tx() as cur:
            cur.execute("SELECT deleted_at FROM artifact WHERE id = %s", (artifact_id,))
            row = cur.fetchone()
            if row is None:
                raise KeyError(f"artifact {artifact_id} not in catalog")
            if row["deleted_at"] is None:
                cur.execute("UPDATE artifact SET deleted_at = now() WHERE id = %s", (artifact_id,))
                cur.execute(
                    "INSERT INTO audit_event (actor, action, artifact_id, detail) VALUES (current_user, 'tombstone', %s, %s)",
                    (artifact_id, Jsonb({"reason": reason})),
                )

    # --- releases
    def add_release(self, release: Release) -> None:
        """Releases cite record artifacts only (ADR-0015; raises DraftCitationError)."""
        from .standing import check_citable

        check_citable(self.snapshot(), release.artifact_ids, upstream=release.pin_upstream)
        with self._tx() as cur:
            cur.execute(
                """INSERT INTO release (id, study_id, name, description, pin_upstream, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (release.id, release.study_id, release.name, release.description, release.pin_upstream, release.created_at),
            )
            cur.executemany(
                "INSERT INTO release_member (release_id, artifact_id) VALUES (%s, %s)",
                [(release.id, a) for a in sorted(release.artifact_ids, key=str)],
            )

    def add_release_signature(self, signature: ReleaseSignature) -> None:
        """Append a signature (ADR-0016); refused for an unknown release (KeyError), a
        different manifest, or a key that already signed it."""
        from .signing import SignatureError, manifest_bytes

        snap = self.snapshot()
        release = snap.releases[signature.release_id]  # KeyError: unknown release
        if digest_bytes(manifest_bytes(snap, release)) != signature.manifest_digest:
            raise SignatureError(f"signature by {signature.signer} is not over release '{release.name}' as recorded")
        try:
            with self._tx() as cur:
                cur.execute(
                    """INSERT INTO release_signature (release_id, manifest_digest, signer, key_fingerprint, signature, signed_at)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    (signature.release_id, signature.manifest_digest, signature.signer, signature.key_fingerprint,
                     signature.signature, signature.signed_at),
                )  # fmt: skip
        except psycopg.errors.UniqueViolation:
            raise ValueError(f"key {signature.key_fingerprint} already signed release '{release.name}'") from None

    # --- queries
    def get_artifact(self, artifact_id: UUID) -> Artifact:
        with self._tx() as cur:
            cur.execute("SELECT * FROM artifact WHERE id = %s", (artifact_id,))
            if (row := cur.fetchone()) is None:
                raise KeyError(artifact_id)
            return _artifact(row)

    def get_activity(self, activity_id: UUID) -> Activity:
        with self._tx() as cur:
            cur.execute("SELECT * FROM activity WHERE id = %s", (activity_id,))
            if (row := cur.fetchone()) is None:
                raise KeyError(activity_id)
            cur.execute("SELECT artifact_id, role FROM activity_input WHERE activity_id = %s ORDER BY position", (activity_id,))
            return _activity(row, cur.fetchall())

    def _lineage(self, fn: str, artifact_id: UUID) -> set[UUID]:
        with self._tx() as cur:
            cur.execute("SELECT 1 FROM artifact WHERE id = %s", (artifact_id,))
            if cur.fetchone() is None:
                raise KeyError(artifact_id)
            cur.execute(sql.SQL("SELECT artifact_id FROM {}(%s)").format(sql.Identifier(fn)), (artifact_id,))
            return {r["artifact_id"] for r in cur.fetchall()}

    def upstream(self, artifact_id: UUID) -> set[UUID]:
        return self._lineage("upstream_artifacts", artifact_id)

    def downstream(self, artifact_id: UUID) -> set[UUID]:
        return self._lineage("downstream_artifacts", artifact_id)

    # --- GC support
    def live_digests(self) -> set[str]:
        with self._tx() as cur:
            cur.execute("SELECT DISTINCT digest FROM artifact WHERE deleted_at IS NULL")
            return {r["digest"] for r in cur.fetchall()}

    def pinned_artifact_ids(self) -> set[UUID]:
        with self._tx() as cur:
            cur.execute(
                """SELECT m.artifact_id FROM release_member m
                   UNION
                   SELECT u.artifact_id FROM release r JOIN release_member m ON m.release_id = r.id,
                          upstream_artifacts(m.artifact_id) u
                    WHERE r.pin_upstream"""
            )
            return {r["artifact_id"] for r in cur.fetchall()}

    # --- everything, for the rules that walk the graph
    def snapshot(self, study_id: UUID | None = None) -> InMemoryCatalog:
        """The catalog's rows as an `InMemoryCatalog` (one study's, or all), read in one
        transaction. Releases, signatures and GC use it; so can the dashboard."""
        cat = InMemoryCatalog()
        where = sql.SQL("WHERE study_id = %s" if study_id else "")
        args = (study_id,) if study_id else ()
        with self._tx() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")

            def rows(query: LiteralString) -> list[DictRow]:
                cur.execute(sql.SQL(query).format(where=where), args)
                return cur.fetchall()

            cur.execute("SELECT * FROM study WHERE %s::uuid IS NULL OR id = %s", (study_id, study_id))
            for r in cur.fetchall():
                r["anatomical_regions"] = frozenset(r["anatomical_regions"])
                cat.studies[r["id"]] = Study.model_validate(r)
            for r in rows("SELECT * FROM subject {where}"):
                cat.subjects[r["id"]] = Subject.model_validate(r)
            for r in rows("SELECT * FROM workflow_run {where}"):
                cat.workflow_runs[r["id"]] = WorkflowRun.model_validate(r)
            inputs: dict[UUID, list[dict[str, Any]]] = {}
            for r in rows("SELECT ai.* FROM activity_input ai JOIN activity a ON a.id = ai.activity_id {where} ORDER BY ai.position"):
                inputs.setdefault(r["activity_id"], []).append(r)
            for r in rows("SELECT * FROM activity {where}"):
                cat.activities[r["id"]] = _activity(r, inputs.get(r["id"], []))
            for r in rows("SELECT * FROM artifact {where}"):
                cat.artifacts[r["id"]] = _artifact(r)
                if r["deleted_at"] is not None:
                    cat.tombstoned.add(r["id"])
            for r in rows(
                """SELECT DISTINCT ON (e.artifact_id) e.artifact_id, e.detail FROM audit_event e
                   JOIN artifact a ON a.id = e.artifact_id {where} AND e.action = 'tombstone' ORDER BY e.artifact_id, e.id"""
                if where
                else """SELECT DISTINCT ON (artifact_id) artifact_id, detail FROM audit_event
                        WHERE action = 'tombstone' ORDER BY artifact_id, id"""
            ):
                cat.tombstone_reasons[r["artifact_id"]] = r["detail"].get("reason", "")
            digests = {a.digest for a in cat.artifacts.values()}
            cur.execute("SELECT * FROM blob WHERE digest = ANY(%s)", (list(digests),))
            for r in cur.fetchall():
                cat.blobs[r["digest"]] = Blob(digest=r["digest"], size_bytes=r["size_bytes"], created_at=r["created_at"])
            env_ids = {a.environment_id for a in cat.activities.values() if a.environment_id}
            cur.execute("SELECT * FROM software_environment WHERE id = ANY(%s)", (list(env_ids),))
            for r in cur.fetchall():
                r.pop("created_at")
                env = SoftwareEnvironment.model_validate({k: v for k, v in r.items() if k != "id"})
                cat.environments[env.id] = env
            cur.execute("SELECT * FROM agent")
            for r in cur.fetchall():
                cat.agents[r["id"]] = Agent.model_validate(r)
            members: dict[UUID, set[UUID]] = {}
            for r in rows("SELECT m.* FROM release_member m JOIN release r ON r.id = m.release_id {where}"):
                members.setdefault(r["release_id"], set()).add(r["artifact_id"])
            for r in rows("SELECT * FROM release {where}"):
                cat.releases[r["id"]] = Release.model_validate({**r, "artifact_ids": members.get(r["id"], set())})
            cur.execute("SELECT * FROM release_signature WHERE release_id = ANY(%s) ORDER BY signed_at", (list(cat.releases),))
            for r in cur.fetchall():
                cat.release_signatures.setdefault(r["release_id"], []).append(ReleaseSignature.model_validate(r))
        return cat


def _artifact(row: dict[str, Any]) -> Artifact:
    return Artifact.model_validate({k: v for k, v in row.items() if k not in ("kind", "deleted_at")})


def _activity(row: dict[str, Any], inputs: list[dict[str, Any]]) -> Activity:
    data = {k: v for k, v in row.items() if k != "parameters_digest"}
    act = Activity.model_validate({**data, "inputs": [{"artifact_id": i["artifact_id"], "role": i["role"]} for i in inputs]})
    if act.parameters_digest != row["parameters_digest"]:  # parameters must read back exactly
        raise ValueError(f"activity {act.id}: parameters changed in storage")
    return act
