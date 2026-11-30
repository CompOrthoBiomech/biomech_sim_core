# ADR-0015: Draft and record runs - record everything, cite only record runs

- **Status:** Accepted (owner, 2026-11-30)
- **Date:** 2026-11-30

## Context
- Lineage is immutable (ADR-0002, ADR-0003): every activity is recorded, including
  failed ones, and GC evicts bytes but never records.
- Troubleshooting produces a lot of runs. knee_contact had 61 production and 98
  convergence activities by 2026-11-30, of which 4 + 4 are current. The rest are
  failed attempts and superseded strategies. Tombstoning and GC (2026-11-25) freed
  their bytes, but the records stay, and nothing marked which runs may back a claim.
- Other fields solve this the same way: they record everything and publish
  deliberately.
  - Data lakes use write-audit-publish (lakeFS / Nessie branches).
  - Experiment trackers (MLflow, W&B) log every run and promote a few to a registry.
  - DVC keeps experiments separate until they are applied.
  - Regulated V&V counts only runs from controlled code as evidence, and exploration
    is never cited.

  The common point is that *what happened* is immutable, while *whether it may be
  cited* is a separate standing. The same split already exists for artifacts
  (immutable) versus their labels and tombstones (mutable).
- ADR-0012 decision 4 proposed `WorkflowRun.purpose`, which was not implemented yet.

## Decision
1. **One record per study.** There is no separate troubleshooting catalog or study:
   draft runs build on the same ingested data and B-reps, and splitting them would
   break lineage and bring back "which copy is real".
2. **Every workflow run is a *draft* or a *record*, decided automatically when it
   starts** (`WorkflowContext.register_run`, `workflow.draft_reasons_for`). A run is
   a draft if any of these hold:
   - the code tree is dirty or not a git checkout;
   - `biomech_sim_core` is installed from a local directory (not pinned by
     `uv.lock`);
   - its purpose is `exploratory`.

   `WorkflowRun.draft_reasons` lists the reasons (`[]` means record), and the run
   prints a warning when it is a draft. Nobody has to remember to mark anything.
3. **`WorkflowRun.purpose`** is one of `production | verification | calibration |
   validation | exploratory` (ADR-0012 decision 4).
   - The production Snakefile registers `production`; `mesh_convergence.smk`
     registers `verification`.
   - `--config provenance='{purpose: exploratory}'` marks a try-out of any workflow
     as exploratory, which makes it a draft.
4. **Only record artifacts may be cited** (`catalog.standing.check_citable`).
   - An artifact is record if its generating activity belongs to a record run.
     Primary data (ingested with no generating activity) is also record: nothing was
     computed, so there is no code state to judge.
   - Releases enforce this for their members. A release that pins its upstream
     enforces it for everything those members were made from, since a clean result
     built on a draft segmentation is still a draft.
   - V&V40 credibility evidence must apply the same check when it gets a catalog
     API.
   - Work outside any workflow run (e.g. a notebook Tracker) is a draft.
5. **A draft becomes citable by re-running from a clean commit, not by
   relabelling.** A relabel would claim a provenance (clean, pinned code) that the
   run never had. Re-running is cheap where outputs are unchanged: blobs are
   content-addressed, so identical results share bytes.
6. **Drafts stay visible but can be filtered out.**
   - The dashboard marks drafts: a chip on the artifact, a "standing" row in its
     details, and a draft/record chip for each run.
   - A **Record runs only** switch filters the tree and search to what may be
     cited.
7. **Retention policy for drafts:**
   `python -m biomech_sim_core.maintenance gc <study> --superseded --drafts-only
   --older-than 14d --execute` tombstones superseded draft outputs older than 14 days
   (spool `TombstoneRecord`), then runs GC. Current artifacts, their upstream and
   anything a release pins are never tombstoned. Records stay, so "what did we try?"
   can still be answered.
8. **Older records** (before this ADR, with no `draft_reasons`) are drafts.

## Consequences
+ Troubleshooting stays fully recorded and searchable, but it cannot leak into a
  release or into credibility evidence.
+ The rule is mechanical and checked when a run starts. That matters given the DVC
  experience (ADR-0003): nothing depends on remembering to tag runs.
+ Storage for drafts is bounded by the retention policy.
- **Every knee_contact and knee_fe run so far is a draft** (dirty tree; older
  records). The first record runs will be a production run and a convergence run
  from a clean commit with a pinned core (`provenance.require_clean_tree` can enforce
  this for production).
- A clean commit does not make a run good, only reproducible. Scientific acceptance
  of a record run (e.g. convergence verdicts) remains a separate review, recorded as
  credibility evidence.
- Schema: `workflow_run.purpose` (with a CHECK) and `workflow_run.draft_reasons
  text[]`. The Postgres catalog must enforce the release check in the same
  transaction as the release insert.

## Alternatives considered
- **A separate sandbox catalog / study for troubleshooting:** breaks lineage to
  shared inputs, and promoting results needs a copy or sync. Rejected (decision 1).
- **Manual tags ("this run is final"):** easy to forget and easy to get wrong in
  both directions. Rejected in favour of deciding from the code state.
- **Promotion by relabelling a draft:** misstates provenance. Rejected (decision 5).
- **Deleting troubleshooting records:** violates ADR-0002 immutability and loses
  "what was tried". Rejected; GC already removes their bytes.
