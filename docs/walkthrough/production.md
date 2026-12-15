# 2. The production workflow

## The plan

A dry run lists the steps without running them:

```bash
uv run snakemake --profile profiles/remote -n
```

```text
ingest_segmentation → kneemesh_brep → kneemesh_mesh → build_febio_model → run_febio
    → xplt_to_hdf5 → extract_qois → collect_qois
```

Snakemake decides what to run, in what order, and what to re-run when an input or a
setting changes. It does not move data or record provenance: each rule calls one
plain-Python step, and the step does both ({doc}`../adr/0009-workflow-engine`).

## Running it

```bash
uv run snakemake --profile profiles/remote
```

```text
biomech_sim_core: workflow run 26a26a05-7a62-4fee-bdb2-4a456d82a462; spool -> .biomech_sim/spool
...
9 of 9 steps (100%) done
```

The record run took 12 min 49 s. The steps, with what each made (from the provenance;
see the [next chapter](provenance.md)):

| Step | Time | Makes |
|---|---|---|
| `ingest_segmentation` | 24 s | every source file, stored losslessly (94 files), and the composed label map |
| `kneemesh_brep` | 73 s | B-reps of the cartilage and menisci, surfaces of the bones |
| `kneemesh_mesh` | 250 s | a mesh per structure (VTU, with named node and face sets) and the assembled knee (VTKHDF) |
| `build_febio_model` | 8 s | the FEBio model (`.feb`) |
| `run_febio` | 392 s | the plot file (`.xplt`) and the solver log |
| `xplt_to_hdf5` | 3 s | the results as HDF5, readable without FEBio |
| `extract_qois` | 1 s | the subject's quantities of interest (Parquet) |
| `collect_qois` | < 1 s | all subjects' rows appended to the study's Delta table |

## Steps, handles and blobs

A step looks like this inside (simplified from {func}`biomech_sim_core.steps.geometry.mesh`):

```python
with tracker.activity("kneemesh_mesh", "meshing", subject_id=..., parameters=params) as act:
    paths = {s: act.use(brep, role=f"brep:{s}") for s, brep in breps.items()}
    meshes = run_mesh(config_for(paths, act.workdir))
    for structure, m in meshes.items():
        act.produce(path_of(structure), name=f"{structure}_mesh", metadata=MeshMeta(...))
```

`act.use` records an input and gives the step a read-only copy of its bytes;
`act.produce` hashes an output, stores it in the content-addressed blob store, and
records it as an artifact made by this activity. When the block ends, the activity
(inputs, outputs, parameters, software environment, git commit, user, host, times,
status) is written as one record ({doc}`../adr/0002-prov-model-and-tracker`).

The rule's output is a *handle*: a small JSON file in `handles/` listing the artifacts
the step made. The next step reads the handle, not a path to the data, so files
are never copied around or overwritten:

```json
{
  "activity_id": "469b9e45-...",
  "artifacts": {
    "lateral_tibial_cartilage": {
      "name": "lateral_tibial_cartilage_mesh",
      "digest": "sha256:c5b22c3a...",
      "format": "vtu",
      "metadata": {
        "kind": "mesh", "cell_types": ["hex8"], "cells_by_dimension": {"3": 9624, "2": 5884},
        "quality": {"scaled_jacobian_min": 0.571, "scaled_jacobian_mean": 0.934, "...": "..."},
        "size_factors": {}, "node_sets": ["articular_side", "bone_side", "surface"],
        "frame": {"name": "scanner", "convention": "LPS", "length_unit": "mm"}
      }
    }
  }
}
```

Every spatial artifact states its units and coordinate frame; nothing assumes
millimetres silently.

## The mesh quality gate

Hexahedral meshing can leave a few badly shaped elements at settings no trend
predicts. A small change of an element size moved the worst element of one cartilage
mesh between scaled Jacobian 0.40 and 0.62 ({doc}`../adr/0024-mesh-quality-gate`).
A bad element can stop a solve hours in, so the mesh step checks every element against
a floor set in the config:

```yaml
kneemesh:
  mesh:
    cartilage: {element_size: 0.7, perimeter_size: 0.35, ..., min_scaled_jacobian: 0.3}
    min_scaled_jacobian: {cartilage: 0.3, femoral_cartilage: 0.3, meniscus: 0.2}
```

The floor inside a section is kneemesh's: below it, kneemesh meshes that structure again
with its lengths scaled by a few percent and keeps the first mesh that passes, recording
the factor (`size_factors` above). The top-level floor is the workflow's hard stop: a
mesh still below it fails the step in minutes instead of the solve in hours, and is kept
with the failed activity to look at. In the record run every mesh passed at its
configured sizes:

| Structure | Hexahedra | Lowest scaled Jacobian | Floor |
|---|---|---|---|
| Femoral cartilage | 59,752 | 0.398 | 0.3 |
| Lateral tibial cartilage | 9,624 | 0.571 | 0.3 |
| Medial tibial cartilage | 13,044 | 0.617 | 0.3 |
| Lateral meniscus | 34,048 | 0.450 | 0.2 |
| Medial meniscus | 22,946 | 0.265 | 0.2 |

## The result

The femur is pressed onto the tibia with 1000 N, its rotations held and its
medial-lateral and anterior-posterior translations free. Contact pressure is judged
as *traction pressure*, recovered from the cartilage's stress, which is smoother than
FEBio's contact pressure and less sensitive to contact settings
({doc}`../adr/0023-traction-pressure-for-contact-qois`).

```{figure} _images/tibial_pressure.png
:alt: Traction pressure on the medial and lateral tibial cartilage, seen from above. The medial patch is larger and reaches about 8 MPa; the lateral about 3.3 MPa.

The medial compartment carries most of the load: 99th-percentile traction pressure
8.2 MPa medially against 3.3 MPa laterally. The tibia's reaction is 999.3 N.
```

`collect_qois` appends each subject's quantities of interest to a Delta table
(`.biomech_sim/tables`), with columns tying every row to the activity, artifact and
subject it came from, and records a pinned snapshot of the table version as an
artifact. Analyses read it with polars ({doc}`../adr/0004-delta-tables-lakefs-deferred`).
