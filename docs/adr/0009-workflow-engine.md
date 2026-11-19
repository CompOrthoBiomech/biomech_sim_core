# ADR-0009: Snakemake orchestrating plain-Python steps

- **Status:** Proposed
- **Date:** 2026-11-18

## Context
Owner finds plain Python easier to grasp but worries it invites human error;
Snakemake is appealing for Slurm (Kamiak) and cloud portability.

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

## Consequences
+ The thing that prevents human error (deciding what needs to re-run, submitting
  hundreds of Slurm jobs consistently) is automated; the logic stays plain Python.
+ Steps are testable without Snakemake (call the function with an InMemoryCatalog).
- Two concepts to learn; mitigated by a template Snakefile per study.

## Alternatives considered
- **Plain Python driver scripts:** fine for one subject, error-prone for sweeps and Slurm.
- **Prefect/Dagster:** need a server; more orchestration than we need on HPC.
- **Nextflow:** strong on HPC, but Groovy DSL; Python-first team.
