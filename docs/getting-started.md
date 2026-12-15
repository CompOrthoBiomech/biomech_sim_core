# Getting started

## Install

biomech_sim_core needs Python 3.13 and [uv](https://docs.astral.sh/uv/). From a checkout:

```bash
uv sync --group dev          # the library with every extra, plus pytest, ruff, ty
uv run pytest                # the test suite
```

The heavy dependencies (SimpleITK, VTK, polars, deltalake, psycopg, kneemesh, pyfebio)
are optional extras; `biomech_sim_core.models` imports with pydantic alone. A study
installs only the extras it needs.

To solve FEBio models, put `febio4` on `PATH` (or give its path in the study's config).

## A local catalog (optional)

Studies record provenance to a *spool*, a folder of JSON records next to their data,
and need no database. To keep a PostgreSQL catalog as well, start the one in
`docker-compose.yml` (PostgreSQL 17; the schema is applied on first start) and replay
a study's spool into it:

```bash
docker compose up -d
uv run python -m biomech_sim_core.catalog.spool ingest workflows/knee_contact/.biomech_sim/spool \
    --database-url postgresql://biomech_sim:biomech_sim@localhost:5432/biomech_sim --keep
```

Re-ingesting is harmless. These credentials are for a laptop only. See
{doc}`adr/0025-postgres-catalog-implementation`.

## Start a study

A study is its own git repository, generated from this repository's copier template
({doc}`adr/0011-study-repos-from-template`):

```bash
uvx copier copy gh:CompOrthoBiomech/biomech_sim_core my_study   # asks for slug, title, regions
cd my_study && git init && uv sync
```

It asks for the study's slug, title and anatomical regions, and whether to include a
mesh-convergence sub-workflow. Then set the subjects, labels and settings in
`config/config.yaml` and write the FE model in `steps/model_definition.py`. The
[walkthrough](walkthrough/index.md) shows a complete study built this way.

To run studies on a cluster or a separate solver machine, see [](site.md): paths,
partitions and host names come from your environment, not from the study repository.

## Build these docs

```bash
uv sync --group dev --group docs
uv run sphinx-build -W -b html docs docs/_build/html
```

The walkthrough's figures come from a study's results:
`uv run python docs/scripts/walkthrough_figures.py workflows/knee_contact`.
