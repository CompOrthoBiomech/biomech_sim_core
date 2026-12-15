# Architecture

## Layers
| Layer | Technology | Holds | Why |
|---|---|---|---|
| Catalog | PostgreSQL 16+ | studies, subjects, artifacts, activities, environments, lineage, releases, audit | relational integrity + JSONB flexibility + recursive lineage queries (ADR-0001) |
| Blob store | content-addressed; local/HPC FS first, S3-compatible later | all file bytes | immutable, dedup, no pointer files (ADR-0003) |
| Results tables | Delta Lake (Parquet) via polars/delta-rs | scalar & tabular outputs with lineage columns | fast analytics, time travel for pinned analyses (ADR-0004) |
| Capture | `Tracker` + environment capture | - | provenance recorded automatically by the API used to read/write data (ADR-0002) |
| Intake | Orthanc or XNAT + de-id (CTP/DicomEdit) | DICOM with PHI | keep PHI out of research zone (ADR-0006) |

## Core data model (W3C PROV)
```text
Agent ──wasAssociatedWith── Activity ──used(role)──► Artifact
                               ▲                       │
                               └──── wasGeneratedBy ───┘
Activity ──ranIn──► SoftwareEnvironment (content-addressed: packages, tools, container, git)
Artifact ──digest──► Blob (bytes in store)
Release ──pins──► Artifact (+ upstream)
ReleaseSignature ──signs──► Release manifest (ADR-0016)
```

## Typical pipeline
The reference studies' tools, as an example; any stage can use other tools
(see [](your-tools.md)), and the Tracker records them the same way.
```text
[intake / partner]  DICOM ─deidentify─► CT.nrrd ─segment─► labels.nrrd
[kneemesh]          labels ─assemble─► multilabel.nrrd ─brep─► *.brep / bone surfaces
                           ─mesh─► <structure>.vtu + knee.vtkhdf (named sets, quality)
[pyfebio]           mesh ─build_model─► model.feb ─simulate(FEBio)─► run.xplt + log
                         ─xplt→hdf5─► run.hdf5 ─qc(fidelity)─► report (gates xplt eviction)
                         ─hdf5→vtkhdf─► run.vtkhdf (viewing)  ─extract─► Delta rows
[analysis]          Delta table@vN ─analysis─► figures / V&V40 evidence
```
Every arrow is an `Activity`; every node is an `Artifact`.

## Write path (crash-safe)
1. Activity starts; inputs declared via `act.use()` (materialized read-only/hardlinked).
2. Outputs: `act.produce(path, ...)` -> hash -> blob `put` (atomic rename).
3. On success: ONE catalog transaction writes activity, usages, blobs, artifacts.
4. On failure: activity recorded as FAILED, no outputs; blobs become orphans -> GC.

## Workflow engines
The Tracker is engine-agnostic. Snakemake is the recommended orchestrator (HPC/SLURM
friendly, Python); each rule's script opens a `tracker.activity(...)`. A
`WorkflowRun` groups the activities of one invocation. Generic steps are
`biomech_sim_core.steps`; each study is its own repo generated from `template/`
(ADR-0011) holding only its Snakefile, config and FE model. Steps wrap any tool (command-line
program or Python library); nothing in the catalog is specific to one solver or mesher.

## Deployment tiers
1. **Dev/laptop:** InMemoryCatalog or Postgres in docker compose; LocalBlobStore.
2. **Lab server:** Postgres (backups, roles), blob store on NAS/RAID, nightly GC plan report.
3. **HPC/cloud:** Postgres managed service (BAA if PHI-adjacent), S3-compatible blobs
   (Ceph RGW / SeaweedFS / Garage / AWS S3), containers via Apptainer.
