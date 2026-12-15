# biomech_sim_core

Provenance-tracked data management for computational biomechanics. Medical images,
segmentations, geometry, meshes, model definitions, simulation results and logs are
stored once, by content, and every one of them can answer two questions: *how was this
made?* and *what was made from it?*

A study is its own git repository. Its workflow (Snakemake) calls shared steps from
this library (ingest, meshing with [kneemesh](https://github.com/CompOrthoBiomech/kneemesh),
FEBio models with [pyfebio](https://github.com/febiosoftware/pyfebio), results tables),
and each step records what it used, what it made, its parameters, the software and the
git commit, without anyone running a sync command.

:::{tip}
New here? Start with [](getting-started.md), then follow the
[walkthrough](walkthrough/index.md): a real knee contact study, from segmentation to a
converged mesh, a flexion simulation and robotic test data.
:::

**Learn:** [install and start a study](getting-started.md), then the
[walkthrough](walkthrough/index.md) in six short chapters: the study repository,
the production workflow, what provenance it recorded, mesh convergence, flexion, and
ingesting robotic test data. Then [adapt it to your site](site.md): cluster, storage,
solver machine and database, kept outside the public repositories.

**Understand:** the [architecture](architecture.md), the [requirements](requirements.md)
it answers, and the [decision records](adr/index.md) behind each design choice.

**Reference:** the [API](api.md), from the pydantic models to the catalogs.

```{toctree}
:hidden:
:caption: Learn

getting-started
walkthrough/index
site
```

```{toctree}
:hidden:
:caption: Understand

architecture
requirements
adr/index
open-questions
```

```{toctree}
:hidden:
:caption: Reference

api
```
