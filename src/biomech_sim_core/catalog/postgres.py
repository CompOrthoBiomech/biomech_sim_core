"""PostgreSQL Catalog implementation.

TODO: implement against schema.sql using psycopg 3 (or SQLAlchemy 2.0 Core).
Guidelines:
  * `record_activity` runs in ONE transaction: insert blobs (ON CONFLICT DO
    NOTHING), activity, activity_input rows, then artifacts.
  * Use upstream_artifacts()/downstream_artifacts() SQL functions for lineage.
  * Use separate DB roles: `bms_writer` (pipelines), `bms_reader`
    (analysis), `bms_admin` (migrations, GC). Only admin may tombstone.
  * Write an audit_event for exports and GC actions.
"""

from __future__ import annotations


class PostgresCatalog:  # pragma: no cover - placeholder
    def __init__(self, dsn: str) -> None:
        raise NotImplementedError("PostgresCatalog is a stub; see module docstring.")
