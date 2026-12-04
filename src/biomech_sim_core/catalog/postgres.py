"""PostgreSQL Catalog implementation.

TODO: implement against schema.sql using psycopg 3 (or SQLAlchemy 2.0 Core).
Guidelines:
  * `record_activity` runs in ONE transaction: insert blobs (ON CONFLICT DO
    NOTHING), activity, activity_input rows, then artifacts.
  * Use upstream_artifacts()/downstream_artifacts() SQL functions for lineage.
  * Use separate DB roles: `bms_writer` (pipelines), `bms_reader`
    (analysis), `bms_admin` (migrations, GC). Only admin may tombstone.
  * Write an audit_event for exports and GC actions.
  * Make inserts idempotent (ON CONFLICT DO NOTHING on ids): spooled records may be
    re-ingested, and study/subject/agent records repeat on every workflow run.
  * `end_workflow_run` sets outcome, ended_at and outcome_note only where outcome is
    NULL (the first ending stands; ADR-0019).
  * `add_release` (and credibility evidence) must refuse draft artifacts: reuse
    `catalog.standing.check_citable` semantics (ADR-0015) in one transaction.
  * `add_release_signature` rebuilds the manifest (`catalog.signing.release_manifest`)
    from the rows and refuses a signature whose `manifest_digest` differs (ADR-0016).
  * Raise KeyError when an activity's input artifact is missing (FK violation), so
    `ingest_spool` defers the record and retries it after the others.
"""

from __future__ import annotations


class PostgresCatalog:  # pragma: no cover - placeholder
    def __init__(self, dsn: str) -> None:
        raise NotImplementedError("PostgresCatalog is a stub; see module docstring.")
