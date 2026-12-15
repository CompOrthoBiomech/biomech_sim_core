# ADR-0011: One git repo per study, generated from a copier template

- **Status:** Accepted
- **Date:** 2026-11-20

## Context
Studies were being built as directories under `workflows/` by copying an existing
one (`knee_contact` was a copy of `knee_fe`). The copies differed only in
`steps/model_definition.py`, so every shared step was duplicated, and fixes would have
to be made in each copy. Each study also needs its own history, collaborators and
dependency pins, and should not tie up this repo's history. The owner's DVC pain points
apply: nothing may depend on someone remembering to sync pointer files or submodules.

## Decision
- **biomech_sim_core** is the versioned library, the study template and the home of
  the reference workflows.
  - Generic steps (ingest, kneemesh B-rep/mesh, FEBio build/run/convert, QoIs) are
    `biomech_sim_core.steps`, behind extras: `[kneemesh]`, `[febio]`, and `[workflow]`,
    which also pulls in Snakemake.
  - `febio.build_model` takes the study's model as a `build` callable and records its
    `module:qualname` as the activity's code_ref.
- **Each study is its own git repo**, generated with
  `uvx copier copy gh:CompOrthoBiomech/biomech_sim_core <study>`. It contains:
  - the Snakefile, profiles, configs and `steps/model_definition.py` (the science);
  - `pyproject.toml` with a git source for biomech_sim_core, and a committed `uv.lock`,
    which pins the exact core commit.
- **Template updates** reach studies via `copier update`, as a reviewable merge.
  **Core updates** reach studies via `uv lock --upgrade-package biomech-sim-core`.
  Both are deliberate, committed changes.
- **Reference workflows stay here.** `workflows/knee_fe` and `workflows/knee_contact` run
  against the working-tree core. `tests/test_template.py` fails if their shared files
  (Snakefile, Slurm profile, cluster config, .gitignore) drift from `template/`.
  `knee_contact` is the template's worked example.
- **Production runs are pinned.** With `provenance.require_clean_tree: true` (set by
  `config/cluster.yaml`), `WorkflowContext.register_run` refuses to start if:
  - the study repo has uncommitted changes to tracked files;
  - the study is not a git checkout;
  - biomech_sim_core is installed from a local directory (the editable dev override).

  It refuses before anything is recorded. `WorkflowRun.workflow_version` is the study
  commit; the core version is in the recorded environment.
- **Data never goes in a study repo.** Inputs (`data/`), blobs, spool and handles are
  gitignored; the catalog and blob store are the record.

## Consequences
- A fix to a shared step is made once, tested here, and adopted per study by bumping the
  lock. Old studies keep running unchanged until they choose to upgrade.
- Studies are small and readable: the science is one file plus config.
- The `workflow_name` on each run comes from the config, so the Snakefile is
  study-agnostic and identical everywhere.
- Developing core and a study together needs the path override in the study's
  `[tool.uv.sources]`. That is allowed for local runs and blocked for production
  runs, so it can't leak into results silently.
- Changing step signatures is now a library API change. Keep it backward-compatible or
  bump the version, and say so in the release notes.
- Snakemake re-runs on input/params changes, not on code changes in the core or
  in `model_definition.py`. Use `--forcerun <rule>` after editing code (unchanged from ADR-0009).
- Follow-ups:
  - Tag core releases (`v0.x.y`) and default `core_rev` to the latest tag.
  - CI should run both reference workflows (FEBio needed) and a `copier copy` smoke test.
  - The GitHub repo must be reachable from the cluster: https if public, ssh keys if private.

## Alternatives considered
- **Studies as directories in this repo:** this repo's history fills with study churn,
  per-study pins get tangled, and the repo can't be shared per collaborator.
- **Git submodules for the core:** a pointer that must be updated and synced by hand,
  the same failure mode as DVC `.dvc` files.
- **Snakemake `module` imports of rules from this repo:** possible, but the DAG would
  live in another repo at another version. Thin rules in the study keep it readable
  (ADR-0009).
- **cookiecutter:** no update path, so generated repos drift silently. copier re-applies
  template changes as a 3-way merge.
