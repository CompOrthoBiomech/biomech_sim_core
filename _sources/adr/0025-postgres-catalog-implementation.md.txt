# ADR-0025: PostgresCatalog: idempotent SQL writes, graph rules on a snapshot

- **Status:** Accepted
- **Date:** 2026-12-15

## Context
ADR-0001 chose PostgreSQL for the catalog, but `PostgresCatalog` was a stub: studies
wrote spools (ADR-0008) and every reader (dashboard, GC, releases, signing) loaded them
into `InMemoryCatalog`. Before the repo goes public, a local PostgreSQL (docker compose)
should hold a study's catalog. The rules that walk the provenance graph - what may be
cited (ADR-0015, ADR-0019), release manifests (ADR-0016), GC pins - are written once,
against `InMemoryCatalog`, and must not diverge between the two catalogs: a signature
made from one must verify from the other.

## Decision
- `catalog.postgres.PostgresCatalog` (psycopg 3, plain SQL on `schema.sql`) implements
  the full `Catalog` protocol. Pipelines still write spools; `python -m
  biomech_sim_core.catalog.spool ingest <spool> [--database-url] [--keep]` replays them.
- Writes are idempotent: ON CONFLICT DO NOTHING on ids, so spools can be re-ingested and
  repeated study/subject records are harmless. The first record stands for studies,
  subjects, runs, activities, artifacts and blobs; agents are upserted. `InMemoryCatalog`
  now keeps the first study/subject too (before: the last, so `created_at` was the
  latest run's).
- `record_activity` is one transaction and raises KeyError for a missing input, so
  `ingest_spool` defers it. `end_workflow_run` keeps the first ending; `tombstone` sets
  `deleted_at` once and writes an `audit_event` with the reason.
- Lineage and GC queries are SQL (`upstream_artifacts()` / `downstream_artifacts()`).
  Releases and signatures run the existing rules on `snapshot()`, an `InMemoryCatalog`
  read in one repeatable-read transaction (optionally one study's).
- Fidelity: sessions run in UTC; `activity_input.position` keeps `Activity.inputs` in
  order (schema change: the key is now (activity_id, position)). Reading an activity
  checks that its parameters hash as recorded. The tests ingest one spool into both
  catalogs and require equal records and identical release manifests.

## Consequences
- `docker compose up -d` gives a working catalog; `tests/test_postgres_catalog.py` runs
  against it (each test in a fresh database) and is skipped when no server answers.
- Snapshots load every row of a study: fine at our sizes (knee_contact: 207 artifacts,
  83 records, ingested in ~1.4 s), not for millions of artifacts.
- No deployed database had the old `activity_input` key, so there is no migration.
- Still to do: DB roles (`bms_writer`, `bms_reader`, `bms_admin`), Alembic migrations
  before the first shared server, credibility-evidence writes, and the dashboard
  reading from Postgres (today it reads spools).

## Alternatives considered
- **SQLAlchemy Core:** more machinery for ~20 statements; psycopg alone is enough.
- **Re-implementing citability and manifests in SQL:** two implementations of rules
  that must agree byte for byte; the snapshot reuses the tested one.
- **Writing to Postgres directly from pipelines:** compute nodes may lack DB access
  (ADR-0008); the spool stays the one write path.
