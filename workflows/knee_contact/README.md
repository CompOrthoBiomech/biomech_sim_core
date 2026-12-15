# knee_contact: femoral compression of a hex8 knee with menisci

Open Knee(s) specimen oks003 (its SimTK segmentations, patella excluded): rigid tri3 femur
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
scripts/fetch_oks003_segmentation.sh                   # input: SimTK masks (anonymous, ~7 GB)
uv run snakemake --profile profiles/local -n           # dry run: the plan
uv run snakemake --profile profiles/local              # run (FEBio ~3 min on 20 cores)
uv run python -m biomech_sim_core.catalog.spool show .biomech_sim/spool
```

FEBio must be on `PATH` (or set `febio.executable` in `config/config.yaml`).

## Input data (ADR-0022)

The segmentation comes from Open Knee(s) oks003's archive on SimTK (Subversion revision
3413, CC BY 4.0): one NIfTI mask per structure and segmenter, mostly int16 on the full
MRI grid. `ingest_segmentation` stores every file, the masks cropped to their voxels as
uint8 gzip NRRD (checked to restore the source exactly; 7.1 GB -> 1.6 MB), records each
file's SHA-256, and composes the label map from the masks named in `config/config.yaml`
(`subjects.knee001.segmentation.compose`). That composition is kneemesh's
`examples/knee.nrrd` voxel for voxel, which this study used before 2026-12-08.

The specimen's robotic joint tests (simVITRO; laxity and combined loads at 0-90 deg,
passive flexion) are ingested on request by `workflows/joint_mechanics.smk`
(`config/joint_mechanics.yaml`): the export is kept whole, and each processed trial
becomes a Parquet `experiment` artifact, with the configuration (MRI-sphere probes,
landmarks, sensor transforms) as JSON. The export needs a SimTK login: download
`joint_mechanics-oks003.zip` from the oks003 package and extract it to
`data/knee001/joint_mechanics`.

```bash
uv run snakemake -s workflows/joint_mechanics.smk --profile profiles/local
```

Once a record run has ingested them, the local copies can go: the command checks each
file's SHA-256 against the ingest records and the blobs, and only deletes what they hold.

```bash
uv run python -m biomech_sim_core.maintenance discard-sources . data/knee001/simtk_segmentation          # dry run
uv run python -m biomech_sim_core.maintenance discard-sources . data/knee001/simtk_segmentation --execute
```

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
`vtkProbeFilter`. A field passes when the gamma index (agreement with the next finer
level within 5% of its 99th percentile or a 0.05 mm shift) is <= 1 on at least 95% of
its compared volume (ADR-0021); the pass rate and the volume-weighted RMS change are
reported. Items near zero in both levels (unloaded tissue) are left out. Each level's
99th/95th percentiles and single-element peaks are reported, not judged. The bone shells
are refined along with the soft tissue, and meniscus elements within 10% of the
horn-to-horn arc of either horn are left out (horn attachments concentrate stress). The
femur's AP/ML translations are free, and the levels are compared as solved: its settled
translation must change by no more than 0.05 mm to the next finer level (`free_bodies`).
`replay` instead re-solves the coarser levels along the finest level's path (ADR-0017
item 8).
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

## Flexion to 90 degrees (sub-workflow, on request)

`workflows/flexion.smk` with `config/flexion.yaml`: the production mesh (h0_7, the
converged level) loaded to 200 N, then flexed to 90 deg at 1 deg per plotted state, with
ML/AP translations and varus-valgus and internal-external rotations free. Everything
else is production's; `config/flexion.yaml` overrides only the joint phases and plot
variables (no nodal stress/strain). The production workflow does not depend on it, so it
runs only when asked for:

```bash
uv run snakemake -s workflows/flexion.smk --profile profiles/remote -n
uv run snakemake -s workflows/flexion.smk --profile profiles/remote
```

It reuses the production segmentation, B-rep and mesh handles and records its runs as
`knee_contact_flexion`. Outputs: `handles/flexion/<subject>/`, QoIs in the Delta table
`knee_contact_flexion_qois`. The mesh was verified in compression at full extension, not
in flexion. Needs the patched FEBio (ADR-0020).

## Making it a real study

Don't copy this directory: generate a study repo from the template (ADR-0011),

```bash
uvx copier copy gh:CompOrthoBiomech/biomech_sim_core my_study
```

then set subjects, labels and settings in `config/config.yaml`, and write the study's
FE model in `steps/model_definition.py:build_model`.

## Solving on another machine

```bash
uv run snakemake --profile profiles/remote      # also with -s workflows/mesh_convergence.smk or flexion.smk
```

Runs FEBio on the Windows machine in `config/remote.yaml` (an alias in your `~/.ssh/config`)
and everything else here (ADR-0018). Keep this computer awake until it ends. A dropped
connection is fine; Ctrl-C stops the remote solves too.

If you stop a run (Ctrl-C) or it is killed, nothing it made is used: the next run starts from
the results before it. To continue from its finished steps instead, for a draft, add
`--config provenance='{resume_aborted: true}'`.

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
