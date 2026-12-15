# Getting started

This page installs the library, starts a study of your own, and (optionally) sets up a
database. If words like *artifact*, *spool* or *catalog* are new, read
[](concepts.md) first; it takes five minutes.

## Install

biomech_sim_core needs Python 3.13 and [uv](https://docs.astral.sh/uv/), a tool that
installs Python and the packages a project needs into the project's own environment
(nothing system-wide). From a checkout of this repository:

```bash
uv sync --group dev          # the library with every extra, plus pytest, ruff, ty
uv run pytest                # the test suite
```

The heavy dependencies (SimpleITK, VTK, polars, deltalake, psycopg, kneemesh, pyfebio)
are optional extras; `biomech_sim_core.models` imports with pydantic alone. A study
installs only the extras it needs.

The reference studies solve with FEBio: to run them, put `febio4` on `PATH` (or give
its path in the study's config). Your own studies need only the tools their steps use
([](your-tools.md)).

## A local catalog (optional)

You can skip this section: studies need no database. They write their records to a
*spool*, a folder of small JSON files next to their data, and the dashboard reads those
directly. A database (PostgreSQL) becomes useful when a group wants one shared catalog
across many studies; you never write queries for it yourself. To try one on your own
machine, with [Docker](https://docs.docker.com/get-started/), start the one in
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

It asks for a short name (*slug*), a title and the anatomical regions, and whether to
include a mesh-convergence sub-workflow. Then set the subjects, labels and settings in
`config/config.yaml` and write the model in `steps/model_definition.py`. The template
starts from the reference knee workflow (kneemesh, FEBio); replace any step with your
own tools as described in [](your-tools.md). You can do all of this by hand or with an AI coding
assistant; see [](working-with-ai.md). The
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
