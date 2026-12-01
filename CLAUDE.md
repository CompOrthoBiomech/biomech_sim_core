# CLAUDE.md - agent guide for biomech_sim_core

## What this project is
A Python library + deployment templates for provenance-tracked data management in
computational biomechanics (image-based FE modelling, knee mechanics). Each *study*
gets a catalog (PostgreSQL), a content-addressed blob store, and Delta results tables.

Read before designing anything: `docs/requirements.md`, `docs/architecture.md`,
`docs/adr/*.md` (decisions + rationale), `docs/open-questions.md`.

## Owner context & preferences
- Domain expert in biomechanics simulation; NOT a data-engineering specialist -
  explain data-architecture trade-offs plainly, recommend one option.
- Daily tools: Python, pydantic (v2) everywhere, VTK, SimpleITK, HDF5, Parquet + polars.
- Image formats: NRRD preferred, NIfTI accepted. Simulation: FEBio, an in-house
  fast knee simulator (Python), Newton (GPU physics) planned.
- Related owner projects (pipeline stages this suite tracks):
  - **kneemesh** (github.com/CompOrthoBiomech/kneemesh): segmentation -> B-rep -> mesh;
    pydantic configs, VTU/VTKHDF outputs with named sets. Adapter notes: `adapters/kneemesh.py`.
  - **pyfebio** (github.com/febiosoftware/pyfebio): pydantic(-xml) FEBio model builder +
    xplt -> HDF5 converter. Adapter notes: `adapters/febio.py`, ADR-0010.
  - An in-house fast knee simulator (Python); Newton (GPU physics) planned.
- Infrastructure: WSU Kamiak HPC (Slurm, no DB hosting) and CougShare (campus SMB share); no cloud
  budget. Postgres host TBD (WSU ITS VM preferred; see ADR-0008).
  Compute nodes may lack DB access -> `catalog/spool.py` (ADR-0008).
- Past pain with DVC: unbounded remote growth (scary GC) and git/.dvc pointer
  files drifting out of sync. Designs must not depend on humans remembering to
  run sync commands. See ADR-0003.

## Non-negotiable invariants
1. **Artifacts are immutable.** New content = new artifact. Never mutate bytes or records
   (only `labels` and the tombstone may change).
2. **Bytes before rows.** Blob `put` must complete before any catalog row references it.
   Orphan blobs are acceptable (GC handles them); dangling references are not.
3. **Every derived artifact has `generated_by`.** Pipelines use `Tracker.activity()`;
   never write to the blob store or catalog directly from pipeline code.
4. **No PHI in the research catalog.** `PhiLevel.IDENTIFIED` is rejected by models and
   by DB CHECK constraints. Head/neck surfaces & meshes count as potentially identifying.
   **Whenever a study, dataset or feature touches head, face, jaw/TMJ, neck or cervical
   spine, remind the owner about facial re-identification (ADR-0006)** - the owner asked
   for this reminder; `Study` enforces it in code too.
5. **Units and coordinate frames are explicit** on every spatial or physical artifact
   (`UnitSystem`, `CoordinateFrame`). Never assume mm or LPS silently.
6. **GC is two-phase** (plan -> execute) with a grace period and release pins; it evicts
   bytes but never deletes catalog rows.
7. `src/biomech_sim_core/models/` and `src/biomech_sim_core/catalog/schema.sql` must stay in sync.

## Conventions
- Python >= 3.13 (matches kneemesh), `uv` + `uv_build` backend, `ruff` format+lint, `pytest`.
- Pydantic models: `BioSimModel` base (frozen, extra="forbid"). Kind-specific artifact
  metadata is a discriminated union on `kind`; add a new kind by adding a model in
  `models/artifact.py`, the enum value in `schema.sql`, and a test.
- Heavy optional deps (SimpleITK, VTK, polars, deltalake, psycopg) are imported inside
  submodules behind extras; core `biomech_sim_core.models` must import with pydantic only.
- Generic workflow steps live in `biomech_sim_core.steps` (ingest, kneemesh, FEBio, QoIs)
  as plain functions taking a `WorkflowContext`; Snakemake rules only call them. Each
  study's `steps/model_definition.py` is study-specific science - don't "improve" it
  without the owner.
- Studies are their own git repos generated from `template/` with copier (ADR-0011).
  `workflows/knee_fe` and `workflows/knee_contact` are reference workflows; files they
  share with `template/` must stay identical (`tests/test_template.py`). Changing a
  step's signature is a library API change for every study.
- Record significant design decisions as a new ADR (`docs/adr/NNNN-title.md`, use 0000 template).

## Commands
- `uv sync --group dev` - install
- `uv run pytest` - tests
- `uv run ruff check . && uv run ruff format .`
- `uv run ty check` - type check (ty; config in `[tool.ty]`, defaults = real bugs only)
- `docker compose up -d` - local PostgreSQL
- Workflow (own uv env): `cd workflows/knee_fe && uv sync &&
  uv run snakemake --profile profiles/local` (FEBio on PATH; demo input via
  `scripts/make_synthetic_segmentation.py`)
- Sub-study (e.g. mesh convergence; ADR-0012), from the study root:
  `uv run snakemake -s workflows/mesh_convergence.smk --profile profiles/local`
- New study repo: `uvx copier copy gh:CompOrthoBiomech/biomech_sim_core <name>`
  (local: `uvx copier copy . /tmp/<name>`; then `uv sync`)
- Dashboard (trame; `dashboard` extra, ADR-0014): `uv run biomech-sim-dashboard workflows`
  (study roots or folders of them; search, study tree, lineage, 3-D results). One study's
  results only: `uv run biomech-sim-viewer workflows/knee_contact`. Add `--server --port 8080`
  to skip opening a browser.
- Inspect provenance: `uv run python -m biomech_sim_core.catalog.spool show <spool_dir>`
- Discard superseded re-runs + GC their blobs (dry run without `--execute`; ADR-0003):
  `uv run python -m biomech_sim_core.maintenance gc workflows/knee_contact --superseded --grace 1h --execute`
  (retention for drafts only: add `--drafts-only --older-than 14d`; ADR-0015)
- Runs are *draft* (dirty tree, local core install, exploratory) or *record*; only
  record artifacts may be released/cited (ADR-0015). Try-outs:
  `--config provenance='{purpose: exploratory}'`.
