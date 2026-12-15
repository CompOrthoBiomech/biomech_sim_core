# ADR-0001: PostgreSQL as the metadata & lineage catalog

- **Status:** Accepted
- **Date:** 2026-11-18 (implemented 2026-12-15: ADR-0025)

## Context
Metadata is heterogeneous (per-kind fields) but lineage is relational/graph-shaped and
needs integrity (no artifact may reference a missing activity). Scale is modest
(10^4–10^7 artifacts), far below where distributed databases pay off.

## Decision
PostgreSQL 16+. Core entities as typed columns with foreign keys; kind-specific
metadata as JSONB validated by pydantic (+ `CHECK metadata->>'kind' = kind`);
lineage via recursive CTE functions. Migrations via Alembic. `schema.sql` is the
human-readable reference.

## Consequences
+ ACID transactions make "activity + outputs" atomic.
+ JSONB + GIN index allows queries like "all meshes with `quality.scaled_jacobian_min` < 0.2"
  (the same filter works without a server: `Browser.find`, ADR-0014 update 2026-12-15).
+ Mature backups, roles (RBAC), row-level security, managed offerings with BAAs.
- Requires a server; HPC compute nodes without network need a spool-and-sync mode (open question).

## Alternatives considered
- **MongoDB:** flexible docs but weak cross-document integrity; lineage joins awkward.
- **ScyllaDB/Cassandra:** optimized for huge write throughput; wrong shape for graph queries.
- **Graph DB (Neo4j):** great traversal, but extra system; recursive CTEs suffice at our scale.
- **SQLite:** viable for single-user prototypes (could implement Catalog on it later).
