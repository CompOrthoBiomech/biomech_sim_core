# ADR-0005: Canonical file formats

- **Status:** Accepted
- **Date:** 2026-11-18

## Decision
| Data | Canonical | Accepted at ingest | Reader |
|---|---|---|---|
| Images | **NRRD** (`.nrrd`, gzip) | NIfTI, MHA, DICOM (intake zone only) | SimpleITK |
| Label maps | **NRRD** + label dict in metadata | NIfTI, DICOM-SEG | SimpleITK |
| Surfaces | **VTP** | STL, OBJ | VTK |
| Volume meshes | **VTU**; **VTKHDF** for large/time series | .feb geometry, Gmsh .msh | VTK, h5py |
| Fields / time series | **VTKHDF** or XDMF+HDF5 | .xplt (kept raw + converted) | VTK, h5py |
| Tables | **Parquet / Delta** | CSV | polars |
| Configs / model params | **JSON** validated by pydantic | YAML | pydantic |
| CAD | **STEP** | IGES | - |

## Rationale
Open, self-describing, owner already uses them daily, readable from Python without
proprietary tools. ITK physical space is LPS; NRRD stores `space` explicitly - always
populate `CoordinateFrame` in metadata anyway because VTK formats do not.
