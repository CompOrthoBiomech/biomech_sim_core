# knee_fe: starter workflow

Segmentation → kneemesh (B-rep, mesh) → pyfebio/FEBio (model, run, xplt→HDF5) →
QoIs (Parquet per run, then one Delta table), with provenance recorded at every step.

```
ingest_segmentation → kneemesh_brep → kneemesh_mesh → build_febio_model → run_febio
    → xplt_to_hdf5 → extract_qois ─┐
                    (per subject)  ├→ collect_qois → Delta table + pinned snapshot
                                   ┘
```

## Quick start (workstation)

```bash
cd workflows/knee_fe
uv sync
uv run python scripts/make_synthetic_segmentation.py   # demo input
uv run snakemake --profile profiles/local -n           # dry run: the plan
uv run snakemake --profile profiles/local              # run (~20 s for the demo)
uv run python -m biomech_sim_core.catalog.spool show .biomech_sim/spool
```

FEBio must be on `PATH` (or set `febio.executable` in `config/config.yaml`).

## How it fits together

- **Each step is plain Python** in `biomech_sim_core.steps` (`ingest`, `geometry`, `febio`, `qoi`);
  only the FE model (`steps/model_definition.py`) is this workflow's own code.
  A step opens one tracked activity, reads its inputs from *handle files*, and
  writes one handle file. Steps can be called directly from a notebook or test.
- **Snakemake only wires steps together**: what to re-run, parallelism over
  subjects, Slurm submission. Rule outputs are the handle files in `handles/`
  (small JSON with the produced `Artifact` records); data goes to the blob store.
- **Provenance** goes to the spool (`storage.spool_dir`) as JSON records, later
  ingested into the Postgres catalog (ADR-0008). Every activity records its
  inputs, parameters, Python environment, git commit, user, host and workflow run;
  `run_febio` also records the FEBio binary's path and SHA-256.
- **Re-runs:** Snakemake re-runs a step when its input handle or its `params`
  (the config section it uses) change. Old outputs are not deleted: the catalog
  and the Delta table keep every run, each row tagged with `_activity_id`,
  `_artifact_id`, `_subject_id`. Filter to the latest run per subject in analyses,
  or pin a specific table version via the `knee_qois_snapshot` artifact.

## Making it a real study

Don't copy this directory: generate a study repo from the template (ADR-0011),

```bash
uvx copier copy gh:CompOrthoBiomech/biomech_sim_core my_study
```

then set subjects, labels and settings in `config/config.yaml`, and write the study's
FE model in `steps/model_definition.py:build_model`.

## Slurm cluster

```bash
uv run snakemake --profile profiles/slurm       # inside tmux/screen on a login node
```

The profile adds `config/cluster.yaml` and Slurm resources (FEBio: 8 cores, 16 GB, 12 h -
adjust). `config/cluster.yaml` puts the blob store and spool under `$BIOMECH_SIM_SHARED`
(backed-up group storage) and FEBio's working files under `$BIOMECH_SIM_SCRATCH`; set both
in your shell (the run stops if one is unset). Partition/account and how FEBio is provided
(module or Apptainer image) are site settings: keep them in a site profile outside the
repo (`--profile <site>`, see "Adapting to your site" in the biomech_sim_core docs).
It also sets `provenance.require_clean_tree: true`: the run refuses to start with
uncommitted changes or a local-path `biomech_sim_core`, so every result traces back to
exact commits. Compute nodes never need database access.

## Known issues

- The workflow run id is created in `onstart` and reaches jobs through the
  environment (`BIOMECH_SIM_WORKFLOW_RUN_ID`); Snakemake's Slurm executor submits with
  the caller's environment by default. If a cluster setting strips it, jobs still run
  and record full provenance, just without the link to the run.
