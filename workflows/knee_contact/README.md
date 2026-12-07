# knee_contact: femoral compression of a hex8 knee with menisci

Open Knee(s) geometry (kneemesh `examples/knee.nrrd`, patella excluded): rigid tri3 femur
and tibia, hex8 cartilage and menisci (uncoupled Mooney-Rivlin, v = 0.49; menisci
transversely isotropic with tension-only circumferential fibers), horns rigidly attached
to pinned dummy bodies, placeholder ligaments (pyfebio's example), sliding-elastic contact,
and a Grood & Suntay joint in one analysis step (ADR-0020): 1000 N compression, rotations
held, femur ML/AP free. The model and its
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

- **Each step is plain Python** in `biomech_sim_core.steps` (`ingest`, `geometry`, `febio`, `qoi`);
  only the FE model (`steps/model_definition.py`) is this workflow's own code.
  A step opens one tracked activity, reads its inputs from _handle files_, and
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

## Mesh convergence (sub-workflow)

`workflows/mesh_convergence.smk` with `config/mesh_convergence.yaml` (ADR-0012): the
knee is meshed at four refinement levels (`h1_4` coarse, `h1_0`, `h0_7` = production,
`h0_5`), each is built and solved like production, and
`biomech_sim_core.steps.verification.mesh_convergence` compares, at the end of the load
step, each tissue's stress and strain fields (cartilage: effective and 3rd principal;
menisci: 1st and 3rd principal; cartilage contact pressure) point by point: every
level's field is interpolated to the finest mesh's element (facet) centres with
`vtkProbeFilter`, and the criterion is a weighted RMS change, relative to the next finer
level, <= 5%. Items near zero in both levels (unloaded tissue) are left out. Each
level's 99th/95th percentiles and single-element peaks are reported, not judged. The
bone shells are refined along with the soft tissue, and meniscus elements within 10% of
the horn-to-horn arc of either horn are left out (horn attachments concentrate stress).
The femur's AP/ML translations are free in the load step, and where it settles depends
on the mesh. So h0_5 settles freely, and the coarser levels are solved a second time
(`<level>/replay`) along its path before the fields are compared; the free solves give
each level's settled position. The gamma index (agreement within 5% or a 0.05 mm shift)
is reported next to each RMS change (ADR-0017 items 8 and 9).
Re-running only the comparison (e.g. after changing its config) reuses the solved
levels; no FEBio runs are repeated.
Run from this directory:

```bash
uv run snakemake -s workflows/mesh_convergence.smk --profile profiles/local -n
uv run snakemake -s workflows/mesh_convergence.smk --profile profiles/local
```

It reuses the production segmentation/B-rep handles and records its runs as
`knee_contact_mesh_convergence`. Outputs: `handles/mesh_convergence/<subject>/`
(`mesh_convergence.json` holds the table, summary and difference-map artifacts; the
verdict is also in the summary artifact's metadata). The difference maps show *where* the
levels differ, on the finest mesh: use the map button of a QoI in the dashboard's
convergence table, or open the file in ParaView and colour by `rel_diff_*`:

```bash
uv run python -m biomech_sim_core.fetch handles/mesh_convergence/knee001/mesh_convergence.json differences -o results/
```

The finest level is the costly one (~6x production
elements). Needs pyfebio >= 0.3.1 (earlier versions can't convert FEBio 4.13 plot files).

## Making it a real study

Don't copy this directory: generate a study repo from the template (ADR-0011),

```bash
uvx copier copy gh:CompOrthoBiomech/biomech_sim_core my_study
```

then set subjects, labels and settings in `config/config.yaml`, and write the study's
FE model in `steps/model_definition.py:build_model`.

## Solving on another machine

```bash
uv run snakemake --profile profiles/remote      # also with -s workflows/mesh_convergence.smk
```

Runs FEBio on the Windows machine in `config/remote.yaml` (an alias in your `~/.ssh/config`)
and everything else here (ADR-0018). Keep this computer awake until it ends. A dropped
connection is fine; Ctrl-C stops the remote solves too.

If you stop a run (Ctrl-C) or it is killed, nothing it made is used: the next run starts from
the results before it. To continue from its finished steps instead, for a draft, add
`--config provenance='{resume_aborted: true}'`.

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
