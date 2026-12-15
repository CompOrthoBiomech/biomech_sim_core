# 3. Provenance: what the run recorded

Nothing in the previous chapter wrote provenance by hand, yet every step left a full
record. This chapter looks at it.

## The spool

Steps write provenance to the *spool*, `.biomech_sim/spool`: one JSON file per record
(the study, its subjects, the workflow run, each activity with its outputs, how the run
ended). Files are written atomically, so a crash never leaves half a record, and the
spool needs no database, so it works on cluster nodes that cannot reach one
({doc}`../adr/0008-storage-and-hpc`).

```bash
uv run python -m biomech_sim_core.catalog.spool show .biomech_sim/spool
```

```text
83 records, 32 activities, 207 artifacts
  23:24:47 succeeded ingest_masks                23.7s -> ['2016-08-23-Scene.mrml', 'MANIFEST.sha256', ...]
  23:25:11 succeeded compose_segmentation         0.0s -> ['segmentation']
  23:25:12 succeeded kneemesh_brep               72.5s -> ['femur_surface', 'tibia_surface', ...]
  23:26:26 succeeded kneemesh_mesh              250.4s -> ['femur_mesh', ..., 'assembled_mesh']
  23:30:38 succeeded build_febio_model            8.0s -> ['febio_model']
  23:30:50 succeeded run_febio                  392.2s -> ['febio_log', 'febio_result']
  ...
```

Each activity records what it used (by artifact id and role), its parameters (the
config section it read) and their digest, the software environment (Python packages
and versions, tools such as the FEBio binary with its SHA-256, the git commit and
whether the tree was clean), who ran it, where and when. From these records, any
artifact's full lineage is a graph walk:
the traction pressures above trace back through the HDF5 result, the solve, the `.feb`
model, the meshes and B-reps, to the 94 source files and their SHA-256s.

## Record and draft runs

The run printed no warning, which means it is a *record* run: the study's tree was
clean, `biomech_sim_core` was installed from a pinned commit, and the run was not
marked exploratory. Anything else is a *draft*, and says so when it starts:

```text
biomech_sim_core: this run is a DRAFT (uncommitted changes; exploratory run); its outputs cannot be cited (ADR-0015)
```

Only record artifacts can go into a release or count as credibility evidence, and
only if everything they were made from is record too. A draft becomes citable by
running again from a clean commit, never by relabelling
({doc}`../adr/0015-draft-and-record-runs`). Try-outs are marked as such:

```bash
uv run snakemake --profile profiles/local --config provenance='{purpose: exploratory}'
```

Runs also record how they ended: completed, failed (a step failed; finished steps
count), or aborted (stopped or killed; nothing it made counts). After an aborted run,
the next one starts from the results before it ({doc}`../adr/0019-how-runs-end`).

## Re-runs and storage

Changing a setting re-runs the steps that read it, and everything after them. Nothing
is overwritten: the old artifacts stay in the catalog, *superseded* (no handle points to
them any more). Their bytes can be reclaimed in two phases, a plan you read and then an
execution ({doc}`../adr/0003-content-addressed-blobs`):

```bash
uv run python -m biomech_sim_core.maintenance gc . --superseded --grace 1h              # the plan
uv run python -m biomech_sim_core.maintenance gc . --superseded --grace 1h --execute
```

Records and lineage are never deleted, only bytes; artifacts in a release are never
collected.

## Looking at results

The dashboard shows studies as a tree (study → workflow → subject → step → artifact),
searches them, filters them by metadata values, draws lineage, and renders results in 3-D
({doc}`../adr/0014-dashboard-architecture`):

```bash
uv run biomech-sim-dashboard workflows                 # every study under workflows/
uv run biomech-sim-viewer workflows/knee_contact       # one study's results
```

Search finds things by name; the *Filter by kind and metadata* panel finds them by
value. Kind `mesh`, field `quality.scaled_jacobian_min`, `<`, `0.3` lists five meshes,
worst first: the medial meniscus at every convergence level, from 0.21 at `h1_0` to
0.28 at `h0_5`, and in production (0.27). The same from Python, no database needed:

```python
from biomech_sim_core.catalog.browse import Condition
from biomech_sim_core.dashboard.results import Studies

browser = Studies.load(["workflows/knee_contact"]).browser()
for mesh in browser.find("mesh", [Condition("quality.scaled_jacobian_min", "<", 0.3)]):
    print(mesh.name, browser.current[mesh.id], mesh.metadata.quality["scaled_jacobian_min"])
```

`browser.fields("mesh")` lists what can be filtered on.

To get an artifact out as a named file, for ParaView or a colleague:

```bash
uv run python -m biomech_sim_core.fetch handles/knee001/hdf5.json hdf5 -o results/
```

## A catalog in PostgreSQL

The spool is enough for one study on one machine. For a group, the records are replayed
into PostgreSQL, which adds integrity constraints, lineage queries in SQL and an audit
log ({doc}`../adr/0001-postgres-catalog`, {doc}`../adr/0025-postgres-catalog-implementation`):

```bash
docker compose up -d
uv run python -m biomech_sim_core.catalog.spool ingest .biomech_sim/spool \
    --database-url postgresql://biomech_sim:biomech_sim@localhost:5432/biomech_sim
```

This study's 83 records load in about a second and a half, and read back identical to
the spool.

## Releases

A release names the artifacts a paper or report cites and pins them, with everything
upstream, against garbage collection. It refuses drafts. Signing a release with an SSH
key signs a manifest of every record it depends on, so a later change to any of them is
detected ({doc}`../adr/0016-signed-releases`):

```python
from pathlib import Path

from biomech_sim_core.catalog.signing import sign_release, verify_release
from biomech_sim_core.models import Release

release = Release(study_id=study.id, name="jbiomech-2027", artifact_ids=frozenset({qoi_snapshot.id}))
catalog.add_release(release)  # DraftCitationError if anything is a draft
catalog.add_release_signature(sign_release(catalog, release, Path.home() / ".ssh/id_ed25519", "pi@lab.example"))
verify_release(catalog, release, "allowed_signers")
```
