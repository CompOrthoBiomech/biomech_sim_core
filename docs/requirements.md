# Requirements

## Domain
Computational modelling & simulation in biomechanics: image-based, patient-specific
finite element models (FEBio), a fast in-house knee simulator, and planned GPU
multibody/physics work (Newton).

## Data types
| Kind | Typical formats | Notes |
|---|---|---|
| Medical images | DICOM (intake only) -> NRRD/NIfTI | CT, MR; can be large |
| Segmentations | NRRD/NIfTI label maps | label dictionary required |
| Surfaces | STL (intake) -> VTP | anatomical structures |
| CAD | STEP | implants, fixtures |
| Volume meshes | VTU, FEBio geometry, VTKHDF/XDMF+HDF5 | quality metrics |
| Model definitions | .feb, pydantic JSON configs, USD (Newton) | units must be explicit |
| Simulation outputs | .xplt, HDF5, VTKHDF | large; converted to open formats |
| Scalar/tabular results | Parquet / Delta | cross-run analysis in polars |
| Logs | text | attached to activities |

## Functional requirements
- R1 **Provenance:** for any artifact, answer "how was this made?" (inputs, step,
  parameters, software+versions, container, git commit, who, where, when) and
  "what depends on this?" (impact analysis).
- R2 **Multi-step pipelines** pre- and post-simulation, with branching, re-runs and
  parameter sweeps.
- R3 **Reusable core:** the same schemas/library deploy per study, at lab scale first.
- R4 **Analytics:** cross-run/cross-subject queries over results in polars.
- R5 **Publication/sharing:** freeze a release; sign it (ADR-0016); export RO-Crate.
- R6 **Storage hygiene:** bounded growth with *safe*, understandable GC.
- R7 **Hard to misuse:** no manual sync steps that can be forgotten.

## Compliance requirements
- C1 HIPAA: PHI confined to a restricted intake zone; research zone holds
  de-identified (Safe Harbor / Expert Determination) or limited-data-set (with DUA) data.
- C2 Derived geometry of head/neck may be identifying (face reconstruction).
- C3 Audit trail for access/export/deletion; encryption at rest and in transit; RBAC.
- C4 (Possible) ASME V&V40-style credibility evidence for regulatory work.
