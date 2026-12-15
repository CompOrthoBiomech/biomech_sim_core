# ADR-0003: Content-addressed blob store; catalog-driven versioning (no DVC pointer files)

- **Status:** Accepted
- **Date:** 2026-11-18

## Context
Prior DVC use had two failure modes:
1. **Unbounded remote growth** - GC (`dvc gc`) felt dangerous because "what is still
   needed" was defined by which git commits/branches you remembered to include.
2. **Sync drift** - `.dvc` pointer files committed without `dvc push` (or pulled
   without `dvc pull`) left repos referencing data that wasn't there.

Root cause: data identity lived in git, bytes lived in the remote, and a human had to
keep them in sync.

## Decision
- Bytes stored once under `sha256:<hex>` keys, write-once, atomic rename.
- **The catalog, not git, is the source of truth** for what data exists. Code
  references data by artifact ID or by catalog query, never by pointer file.
  Uploading happens inside `act.produce()` - there is no separate push to forget.
- Ordering invariant: blob written *before* catalog row (orphans OK, dangling refs impossible).
- **GC is defined by the catalog**, not by git history:
  - protected = digests of live (non-tombstoned) artifacts ∪ digests of pinned
    artifacts (releases + their upstream);
  - collectable = stored − protected, older than a grace period (default 7 days);
  - two-phase: `plan_gc()` (dry run, reviewable report) -> `execute_gc(plan)`
    (re-checks before each delete);
  - GC evicts **bytes only**; catalog rows and lineage remain (`blob.state='evicted'`).
- Deleting = tombstoning an artifact (admin role), which makes its bytes eligible
  after the grace period unless pinned.
- Superseded re-runs (e.g. troubleshooting) are discarded with
  `python -m biomech_sim_core.maintenance gc <study> --superseded [--grace 1h] --execute`
  (dry run without `--execute`). It tombstones every artifact the study's handles do
  not need (not current, not upstream of a current one), records each tombstone in
  the spool (`TombstoneRecord`) until the Postgres catalog exists, then runs GC. It
  refuses while Snakemake holds a lock. First use (knee_contact, 2026-11-25): 386
  artifacts tombstoned, 306 blobs / 6.6 GB evicted, 1.2 GB kept.
- The store listing (`LocalBlobStore.iter_digests`) accepts only regular files at
  `sha256/ab/cd/<64 hex>`, and `delete` only valid digests of regular files. A stray
  symlink loop (`sha256/sha256 -> sha256/`, left by troubleshooting) once made the
  listing report blob *directories* as fake digests, which GC would have planned to
  delete.

## Consequences
+ Nothing to forget: no push/pull, no hooks.
+ GC is explainable: "this blob is unreferenced by any live or pinned artifact".
+ Dedup is automatic (identical outputs share a blob).
- Need a policy for evicting *reproducible intermediates* (e.g. raw .xplt after
  conversion) - candidate future feature: evict if `generated_by` activity is
  deterministic and all inputs are present.
- Git no longer "versions the data"; reproducing a past state = query the catalog at a
  release/time, not `git checkout`.

## Alternatives considered
- **DVC with stricter discipline (hooks, `dvc gc --all-commits`):** still git-coupled.
- **lakeFS:** see ADR-0004; deferred.
- **git-annex / Git LFS:** same git-coupling problem.
