# biomech_sim_core

A simulation study makes many files - images, segmentations, meshes, models, results,
logs - and months later the hard question is *which inputs, settings and code gave this
result?* biomech_sim_core keeps that answer for you. Every file a study makes is stored
once and never overwritten, and comes with a record of how it was made: from which
files, by which step, with which settings and which version of the software. The
record is written automatically while the study runs.

It is built for computational biomechanics (image-based finite-element models, knee
mechanics) but is not tied to particular software. Each step of a study can use the
tool you prefer - your own segmentation, mesher or solver - as long as the steps fit
together ([](your-tools.md)). The reference studies happen to use
[kneemesh](https://github.com/CompOrthoBiomech/kneemesh) and
[FEBio](https://febio.org).

:::{tip}
New here? Read [](concepts.md) first - no database or data-engineering background
needed - then [](getting-started.md) and the [walkthrough](walkthrough/index.md): a real
knee contact study, from segmentation to a converged mesh, a flexion simulation and
robotic test data.
:::

**Learn:** [the ideas in plain words](concepts.md), [install and start a study](getting-started.md), then the
[walkthrough](walkthrough/index.md) in six short chapters: the study repository,
the production workflow, what provenance it recorded, mesh convergence, flexion, and
ingesting robotic test data. Then [adapt it to your site](site.md): cluster, storage,
solver machine and database, kept outside the public repositories, and
[use your own tools](your-tools.md) in any step. Work [by hand or with an AI
assistant](working-with-ai.md) - both are first-class.

**Understand:** the [architecture](architecture.md), the [requirements](requirements.md)
it answers, and the [decision records](adr/index.md) behind each design choice.

**Reference:** the [API](api.md), from the pydantic models to the catalogs.

```{toctree}
:hidden:
:caption: Learn

concepts
getting-started
walkthrough/index
your-tools
working-with-ai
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
