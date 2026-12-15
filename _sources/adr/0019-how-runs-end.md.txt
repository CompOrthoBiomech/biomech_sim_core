# ADR-0019: How runs end - aborted runs leave no branches

- **Status:** Accepted (owner, 2026-12-03)
- **Date:** 2026-12-03

## Context
- Each step is recorded when it finishes. A workflow run that was stopped halfway left
  its finished steps as current results, and the next run continued from them. By
  2026-12-03 the current knee_contact convergence results came from six workflow runs.
- Nothing recorded how a run ended, so steps of a stopped run looked like any others.
- A FEBio solve that was killed after it had written part of its plot file was recorded
  as "succeeded, not converged", with the partial file.
- The dashboard's pipeline graph counted every step ever recorded (243), so it changed
  with every attempt. GC does not help: it evicts bytes, never records.
- The owner wants no hard-to-determine branches: aborting a run should cover everything
  it made, including steps that had finished.

## Decision
1. **Every workflow run ends as `completed`, `failed` or `aborted`.**
   - *failed*: a step failed and the workflow stopped by itself. Steps that finished are
     valid, and the next run continues from them, as Snakemake does.
   - *aborted*: it was stopped (Ctrl-C, SIGTERM), or no ending was recorded (killed,
     crashed, power lost).
   - A completed run with failed steps (retried or contained) shows how many.
   - The ending is an appended record (`WorkflowRunEndRecord`), and the first one stands.
2. **The ending applies to everything the run made.** Artifacts and steps look it up from
   their run; nothing is marked one by one, so nothing can be missed.
3. **Nothing from an aborted or unfinished run may be cited**, nor anything built on it,
   even for a release that does not pin its upstream (`catalog.standing.check_citable`).
4. **After an aborted run, the next one starts clean.** The handles the run replaced are
   put back, together with what Snakemake remembers about them, so it plans from the
   results before the run (`runs.py`).
   - After Ctrl-C this happens at once. After a hard kill, the next start does it.
   - Only handles the aborted run wrote or deleted are put back, so another workflow
     running in the same study is not affected.
   - If steps of a killed run are still going, the next run refuses to start.
   - On another machine (e.g. another cluster login node) a dead run cannot be told from
     a living one. `python -m biomech_sim_core.maintenance settle <study> --force` says
     that it is dead.
5. **Resuming is explicit:** `--config provenance='{resume_aborted: true}'` continues from
   the aborted run's finished steps. That run is a draft, and `require_clean_tree` refuses
   it. Resuming is possible until the same workflow is started again without it, or until
   `maintenance gc --superseded --execute`.
6. **A solve that did not end by itself is a failed step** without its plot file. FEBio
   always ends its log with "NORMAL TERMINATION" or "ERROR TERMINATION" unless it was
   killed or crashed. FEBio giving up is still a result with `converged=False`.
7. **The dashboard's graph shows only what the current results depend on.** "Full history"
   shows every step ever recorded.

## Consequences
+ The current results never mix in parts of an aborted run unless someone asked for it.
+ Lineage stays immutable (ADR-0002): records of aborted runs remain, marked as such.
- Finished solves of an aborted run are redone unless it is resumed.
- The Snakefile must call `CTX.prepare()` and `CTX.end_run()`. Studies generated before
  this keep working as before, with "not recorded" as the outcome, until `copier update`.
- Runs before this ADR are "not recorded", and their standing does not change. Two of them
  in knee_contact are record runs (2026-11-30): both finished, and the new record run
  replaces them.
- Only handle files are put back. A study-specific rule that writes other files, or
  appends to a Delta table, leaves those as they are. Rows in the QoI table carry their
  artifact's id, so rows of an aborted run can be told apart.
- Relies on Snakemake's default file-based metadata and on file locks.

## Alternatives considered
- **Deleting what an aborted run recorded:** violates ADR-0002, and loses the logs.
- **Only marking aborted runs, and letting Snakemake continue from their steps:** gives
  exactly the mixed branches this is meant to prevent.
- **Recording steps only when the whole run completes:** a crash would lose the
  provenance of hours of finished solves, and jobs on other nodes would need to hold
  records back.

## Open
- Containing single failures in an optimisation (one failed solve must not fail the run)
  gets its own ADR with the first such workflow.
