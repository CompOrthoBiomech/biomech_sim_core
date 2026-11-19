# biomech_sim_core

A core suite for designing and deploying provenance-tracked data management
systems for computational biomechanics: medical images, segmentations,
geometry, meshes, model definitions, simulation results, and logs.

**Status:** early skeleton. Read [`docs/architecture.md`](docs/architecture.md) first,
then the decision records in [`docs/adr/`](docs/adr/).

## The idea in one picture

```
            ┌──────────────────── restricted intake zone (PHI) ────────────────────┐
 scanner →  │ DICOM (Orthanc/XNAT) → de-identify → pseudonymize → NRRD             │
            └───────────────────────────────┬──────────────────────────────────────┘
                                            │ de-identified only
  ┌─────────────────────────────── research zone ───────────────────────────────┐
  │                                                                              │
  │  pipeline code (git) ── Tracker ──┬──► Blob store (content-addressed bytes)  │
  │  (Snakemake / Python)             │      local FS / HPC FS / S3-compatible   │
  │                                   ├──► Catalog (PostgreSQL)                  │
  │                                   │      studies, subjects, artifacts,       │
  │                                   │      activities, environments, lineage   │
  │                                   └──► Delta tables (Parquet, polars)        │
  │                                          scalar results + lineage columns    │
  │                                                                              │
  │  Export: RO-Crate per release  ·  GC: plan → review → execute                │
  └──────────────────────────────────────────────────────────────────────────────┘
```

## Quick start (dev)

```bash
uv sync --group dev
uv run pytest
docker compose up -d   # PostgreSQL for when PostgresCatalog is implemented
```

Try the end-to-end demo workflow: see [`workflows/knee_fe/README.md`](workflows/knee_fe/README.md).

## Layout

```
src/biomech_sim_core/
  models/      pydantic domain models (the contract) - start here
  catalog/     schema.sql (Postgres DDL), Catalog protocol, in-memory + postgres impls
  storage/     content-addressed BlobStore (local FS; S3 stub)
  capture/     Tracker (activity context manager) + environment capture
  tables/      Delta Lake results tables via polars
  io/          SimpleITK / VTK readers -> artifact metadata
  adapters/    solver adapters: FEBio, in-house fast knee sim, Newton (stubs)
  gc.py        safe two-phase garbage collection
  workflow.py  Snakemake glue: handle files, stable ids, WorkflowContext
workflows/
  knee_fe/     starter Snakemake workflow: segmentation -> kneemesh -> FEBio -> QoIs
docs/
  architecture.md  requirements.md  open-questions.md  adr/
```
