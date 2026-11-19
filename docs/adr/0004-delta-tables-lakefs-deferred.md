# ADR-0004: Delta Lake (via polars) for results tables; lakeFS deferred

- **Status:** Accepted
- **Date:** 2026-11-18

## Context
INL "Project Alexandria" pairs Delta Lake (ACID Parquet tables with time travel)
with lakeFS (git-like branches over an object store). Owner likes Parquet + polars
and wants something that is not clunky or easy to mess up.

## Decision
- **Delta Lake** for scalar/tabular simulation results, written and read with polars
  (`write_delta` / `read_delta` / `scan_delta`, delta-rs - no JVM/Spark).
- Every row carries lineage columns `_activity_id`, `_artifact_id`, `_subject_id`.
- Analyses read a specific table version and record a `TableMeta` artifact with
  `delta_table_uri` + `delta_version` as an input -> figures are pinned to exact rows.
- **lakeFS is not adopted now.** Its main benefit (branch/rollback of the whole lake) is
  covered by immutable blobs + catalog (ADR-0003) and Delta time travel, without
  running another server or teaching branch/merge workflows.

## Consequences
+ Pure-Python stack; works on local disk and S3-compatible stores.
+ Time travel + lineage columns give row-level traceability.
- Delta needs periodic `OPTIMIZE`/`VACUUM`; VACUUM must keep versions referenced by
  catalog TableMeta artifacts (retention >= longest pinned analysis, or pin via releases).
- Revisit lakeFS if we need isolated "experimental branches" of many tables at once.

## Alternatives considered
- **Apache Iceberg:** excellent, but polars/pyiceberg write path less mature for our
  simple use; needs a catalog service. Revisit if multi-engine (Spark/Trino) access appears.
- **Plain Parquet files:** no atomic appends or time travel.
- **Results in Postgres:** fine for small scalars, poor for millions of time-series rows.
