# ADR-0002: W3C PROV data model, captured by a Tracker API

- **Status:** Accepted
- **Date:** 2026-11-18

## Context
Manual provenance logging drifts. Provenance must be a side effect of the normal
way code reads inputs and writes outputs.

## Decision
- Model: PROV Entity/Activity/Agent -> `Artifact`/`Activity`/`Agent`, with `Usage`
  (used) and `Artifact.generated_by` (wasGeneratedBy).
- `SoftwareEnvironment` is content-addressed (python, packages, external tools,
  container digest, git commit + dirty-diff digest) and shared across runs.
- Pipeline code uses `Tracker.activity()` context manager; `act.use()` / `act.produce()`
  are the only I/O paths for tracked data.
- Parameters are JSON, hashed (`parameters_digest`) to enable cache lookups
  ("this step with these params in this env already ran").
- Export: Workflow Run RO-Crate per WorkflowRun/Release for sharing & publication.

## Consequences
+ Provenance is complete by construction for tracked steps.
+ Failed runs are recorded too (debugging, compute accounting). A failed activity
  keeps the outputs produced with `keep_on_failure` (by default: logs, `LogMeta`), so
  an error like "see log" points at a log in the catalog. Partial results are
  dropped. Before 2026-11-30 every output of a failed activity was dropped, leaving
  its blobs unreferenced (GC then evicted three FEBio logs).
+ `Activity.subject_id` records the subject a run was for, so runs without outputs
  (failed ones) can still be listed under their subject. Older records have none and
  are shown as subject "(unknown)".
- Untracked manual steps (e.g. hand-editing a segmentation in 3D Slicer) must be
  recorded via a small CLI/Slicer extension that creates a `manual` activity.

## Alternatives considered
- **AiiDA:** excellent provenance graph, but materials-science oriented, own daemon
  and DB schema; heavy to adapt. Used as design inspiration.
- **Engine-native provenance only (Snakemake/Nextflow reports):** coarse, file-path
  based, not queryable across studies.
