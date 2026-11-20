# knee_contact: femoral compression of a hex8 knee with menisci

Open Knee(s) geometry (kneemesh `examples/knee.nrrd`, patella excluded): rigid tri3 femur
and tibia, hex8 cartilage and menisci, horns rigidly attached to pinned dummy bodies,
sliding-elastic contact, and Grood & Suntay axes. Three steps: distract (contact off),
compress (displacement), load (500 N, femur ML/AP free). The model and its
known FEBio limitations are described in `steps/model_definition.py` and `config/config.yaml`.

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
cd workflows/knee_contact
uv sync
cp ~/gitrepos/kneemesh/examples/knee.nrrd data/knee001/knee.nrrd   # input
uv run snakemake --profile profiles/local -n           # dry run: the plan
uv run snakemake --profile profiles/local              # run (FEBio ~3 min on 20 cores)
uv run python -m biomech_sim_core.catalog.spool show .biomech_sim/spool
```

FEBio must be on `PATH` (or set `febio.executable` in `config/config.yaml`).

## How it fits together

- **Each step is plain Python** in `steps/` (`ingest`, `geometry`, `febio`, `qoi`).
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

1. Copy this directory; set `study.slug` (stable ids derive from it - don't rename later).
2. Put segmentations somewhere outside git (`data/` is ignored) and list subjects
   in `config/config.yaml` with their `source` (e.g. SimTK project URL/version).
3. Set the kneemesh `labels` and `kneemesh.brep` / `kneemesh.mesh` settings.
4. **Replace `steps/model_definition.py:build_model`** with the study's FE model
   (materials, contact, BCs, loading).
5. Choose `qoi.variables` (empty = everything in the plot file).

## Kamiak

```bash
uv run snakemake --profile profiles/kamiak      # inside tmux/screen on a login node
```

The profile adds `config/kamiak.yaml` (lab storage + scratch paths - edit `<lab>`)
and Slurm resources (FEBio: 8 cores, 16 GB, 12 h - adjust). TODOs to confirm on
first use: partition/account names, scratch path, how FEBio is provided
(module or Apptainer image). Compute nodes never need database access.

## Known issues

- The workflow run id is created in `onstart` and reaches jobs through the
  environment (`BIOMECH_SIM_WORKFLOW_RUN_ID`); Snakemake's Slurm executor submits with
  the caller's environment by default. If a cluster setting strips it, jobs still run
  and record full provenance, just without the link to the run.
