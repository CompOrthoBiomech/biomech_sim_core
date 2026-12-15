# ADR-0009: Snakemake orchestrating plain-Python steps

- **Status:** Accepted (starter workflow: `workflows/knee_fe/`)
- **Date:** 2026-11-18 (updated 2026-11-19)

## Context
Owner finds plain Python easier to grasp but worries it invites human error;
Snakemake is appealing for Slurm (the group's cluster) and cloud portability.

## Decision
Use both, each for what it is good at:
- **Each step is plain Python**: a function/script that opens a
  `tracker.activity(...)`, calls kneemesh / pyfebio / the knee simulator, and
  `produce()`s outputs. This is the code you read and debug.
- **Snakemake only wires steps together** (the DAG, re-running what changed,
  parallel fan-out over subjects/parameter sweeps, Slurm submission via the
  `snakemake-executor-plugin-slurm`). Rules call the Python steps through
  `script:` or a small CLI.
- The catalog, not Snakemake's file timestamps, is the provenance record.
  Snakemake's working files live in scratch and are disposable.

## Mechanics (as implemented in `workflows/knee_fe`)
- **Handle files** are the Snakemake outputs: small JSON holding the `Artifact`
  records a step produced (`biomech_sim_core.workflow.ArtifactHandle`). The next step
  reads the handle and `act.use()`s the bytes from the blob store. Compute nodes
  therefore never query the catalog.
- **Stable ids**: study/subject/agent UUIDs derive from names (`stable_uuid`), so all
  jobs agree without a database. The WorkflowRun id is created in `onstart` and
  inherited by jobs via `BIOMECH_SIM_WORKFLOW_RUN_ID`.
- **Re-runs** follow Snakemake's triggers (input, params, code). History is never
  overwritten: catalog and Delta table keep all runs, tagged by activity.
- Rules use `run:` blocks calling `steps.*` functions; steps are importable and
  testable without Snakemake.

## Consequences
+ The thing that prevents human error (deciding what needs to re-run, submitting
  hundreds of Slurm jobs consistently) is automated; the logic stays plain Python.
+ Steps are testable without Snakemake (call the function with an InMemoryCatalog).
- Two concepts to learn; mitigated by a template Snakefile per study.

## Alternatives considered
- **Plain Python driver scripts:** fine for one subject, error-prone for sweeps and Slurm.
- **Prefect/Dagster:** need a server; more orchestration than we need on HPC.
- **Nextflow:** strong on HPC, but Groovy DSL; Python-first team.
