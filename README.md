# biomech_sim_core

[![Release](https://github.com/CompOrthoBiomech/biomech_sim_core/actions/workflows/release.yml/badge.svg)](https://github.com/CompOrthoBiomech/biomech_sim_core/actions/workflows/release.yml)
[![Coverage](https://img.shields.io/endpoint?url=https://comporthobiomech.github.io/biomech_sim_core/coverage.json)](https://github.com/CompOrthoBiomech/biomech_sim_core/actions/workflows/release.yml)
[![Docs](https://img.shields.io/badge/docs-gh--pages-blue)](https://comporthobiomech.github.io/biomech_sim_core/)
[![PyPI](https://img.shields.io/pypi/v/biomech-sim-core)](https://pypi.org/project/biomech-sim-core/)

Keeps track of every file a computational biomechanics study makes - medical images,
segmentations, geometry, meshes, model definitions, simulation results, logs - and of
how each one was made: from which inputs, by which step, with which settings and which
version of the software (its *provenance*). Files are stored once and never overwritten;
the record is written automatically as the study runs.

Any step can use the tools you prefer (segmentation, meshing, solvers, post-processing);
the reference studies use [kneemesh](https://github.com/CompOrthoBiomech/kneemesh) and
[FEBio](https://febio.org). No database is needed to start; PostgreSQL is optional.

**Status:** early and under active development; interfaces may change between
releases. Issues, questions, and feedback are welcome on the
[issue tracker](https://github.com/CompOrthoBiomech/biomech_sim_core/issues).

**Documentation:** <https://comporthobiomech.github.io/biomech_sim_core/> (Sphinx, in [`docs/`](https://github.com/CompOrthoBiomech/biomech_sim_core/tree/main/docs)): the ideas in plain words, getting started, using your own tools, a walkthrough of the
reference knee contact study with its sub-workflows, the architecture, the decision
records ([`docs/adr/`](https://github.com/CompOrthoBiomech/biomech_sim_core/tree/main/docs/adr)) and the API. Build it with
`uv sync --group dev --group docs && uv run sphinx-build -W -b html docs docs/_build/html`.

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
docker compose up -d   # local PostgreSQL 17 (schema applied on first start); its tests skip without it
```

Try the end-to-end demo workflow: see [`workflows/knee_fe/README.md`](https://github.com/CompOrthoBiomech/biomech_sim_core/blob/main/workflows/knee_fe/README.md).

Start a study as its own git repo (ADR-0011):

```bash
uvx copier copy gh:CompOrthoBiomech/biomech_sim_core my_study   # asks for slug, title, regions
cd my_study && git init && uv sync
```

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
  steps/       shared workflow steps: ingest, kneemesh, FEBio build/run/convert, QoIs
  workflow.py  Snakemake glue: handle files, stable ids, WorkflowContext
  fetch.py     export artifacts from the blob store to named files
template/      copier template for a study repo (copier.yml at the root)
workflows/     reference workflows, run against this checkout
  knee_fe/       demo: synthetic segmentation -> kneemesh -> FEBio -> QoIs
  knee_contact/  hex8 knee with menisci under femoral compression (template's example)
docs/          Sphinx site: index, getting-started, walkthrough/ (knee_contact), api,
               architecture.md  requirements.md  open-questions.md  adr/
```

## License

Apache License 2.0; see [`LICENSE`](https://github.com/CompOrthoBiomech/biomech_sim_core/blob/main/LICENSE).
