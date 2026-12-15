# API reference

The pydantic models are the contract: start there. Pipelines use the tracker and the
shared steps; the catalogs, storage and tables sit underneath.

## Models

```{eval-rst}
.. automodule:: biomech_sim_core.models.study
.. automodule:: biomech_sim_core.models.artifact
.. automodule:: biomech_sim_core.models.provenance
.. automodule:: biomech_sim_core.models.common
.. automodule:: biomech_sim_core.models.credibility
```

## Capture

```{eval-rst}
.. automodule:: biomech_sim_core.capture.tracker
.. automodule:: biomech_sim_core.capture.environment
```

## Workflow steps

```{eval-rst}
.. automodule:: biomech_sim_core.workflow
.. automodule:: biomech_sim_core.steps.ingest
.. automodule:: biomech_sim_core.steps.geometry
.. automodule:: biomech_sim_core.steps.febio
.. automodule:: biomech_sim_core.steps.qoi
.. automodule:: biomech_sim_core.steps.verification
.. automodule:: biomech_sim_core.grood_suntay
.. automodule:: biomech_sim_core.remote
.. automodule:: biomech_sim_core.runs
```

## Catalog

```{eval-rst}
.. automodule:: biomech_sim_core.catalog.base
.. automodule:: biomech_sim_core.catalog.memory
.. automodule:: biomech_sim_core.catalog.postgres
.. automodule:: biomech_sim_core.catalog.spool
.. automodule:: biomech_sim_core.catalog.standing
.. automodule:: biomech_sim_core.catalog.signing
.. automodule:: biomech_sim_core.catalog.browse
```

## Storage, tables and files

```{eval-rst}
.. automodule:: biomech_sim_core.storage.base
.. automodule:: biomech_sim_core.storage.local
.. automodule:: biomech_sim_core.tables.delta
.. automodule:: biomech_sim_core.io.febio_result
.. automodule:: biomech_sim_core.io.mesh
.. automodule:: biomech_sim_core.io.imaging
.. automodule:: biomech_sim_core.io.labelmask
.. automodule:: biomech_sim_core.io.simvitro
.. automodule:: biomech_sim_core.fields
.. automodule:: biomech_sim_core.knee.meniscus
```

## Maintenance

```{eval-rst}
.. automodule:: biomech_sim_core.gc
.. automodule:: biomech_sim_core.maintenance
.. automodule:: biomech_sim_core.fetch
.. automodule:: biomech_sim_core.config
```
