# 6. The robotic test data

oks003 was also tested on a robotic joint simulator (simVITRO): passive flexion, laxity
tests and combined loads at 0, 30, 60 and 90°. Those data are what the model will
eventually be compared with, so the study ingests them with the same care as the
segmentation ({doc}`../adr/0022-ingest-archived-sources-losslessly`).

## Ingesting an archive whole

The export (`joint_mechanics-oks003.zip`, about 0.9 GB) needs a free SimTK login.
Extract it to `data/knee001/joint_mechanics`, then:

```bash
uv run snakemake -s workflows/joint_mechanics.smk --profile profiles/local
```

`config/joint_mechanics.yaml` says where the export is and records its source: name,
URL, version, licence and apparatus. The step keeps the export whole, as one archive
artifact holding every file's SHA-256, and converts the tibiofemoral data into
artifacts an analysis can use directly:

- one `experiment` time series per processed trial (Parquet), tagged with its condition
  and flexion angle, such as `005_A-P Laxity 30deg` (laxity, 30°) or
  `015_CombinedLoads 90deg` (combined loads, 90°), each also in the simulator's
  physical left-knee representation;
- `joint_mechanics_setup`: the configuration (sphere probes, landmarks and sensor
  transforms) as JSON.

The record run made 34 artifacts in 24 s: the archive, 16 trials in both
representations, and the setup.

The segmentation was ingested the same way in production: each of the 94 mask files
was stored as a cropped 8-bit NRRD, checked to restore the original exactly (7.1 GB
became 1.6 MB), with every original's SHA-256 in the record.

## Discarding the local copies

Once a record run has ingested a source, its local copy is redundant. The originals
stay in their archive and the study holds everything it needs. `discard-sources` deletes
a folder only after checking each file's SHA-256 against the ingest records and the
blob store, and it starts with a dry run:

```bash
uv run python -m biomech_sim_core.maintenance discard-sources . data/knee001/joint_mechanics
```

```text
data/knee001/joint_mechanics: 1115 of 1115 files are held by ingested artifacts (0.93 GB)
dry run: nothing deleted (add --execute)
```

After the record run, both source folders were discarded this way (8.05 GB), and a
dry run of every workflow still had nothing to do.

## What comes next

Nothing reads the trials back into a simulation yet. Comparing the model with them,
for example simulated against measured laxity at 30°, would be validation in V&V40's
sense: a new activity of type `validation`, using the `experiment` artifacts as inputs,
so the comparison's lineage reaches both the model and the robot
({doc}`../adr/0007-vv40-credibility`).
