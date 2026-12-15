# Walkthrough: a knee contact study

This walkthrough follows a real study, `workflows/knee_contact`, from a folder of
segmentation masks to results you could cite. It is the repository's reference study:
the copier template generates studies shaped like it, and the numbers and figures
here come from its clean record run of 14 December 2026.

The specimen is Open Knee(s) oks003, a cadaver knee with published segmentations and
robotic joint tests (CC BY 4.0). The model is the tibiofemoral joint: rigid femur and
tibia, hexahedral cartilage and menisci, placeholder ligaments, and a Grood & Suntay
joint that loads the femur against the tibia.

The study meshes with kneemesh and solves with FEBio, so those tools appear throughout.
What the walkthrough shows about provenance, convergence and record runs applies to any
tools; see [](../your-tools.md) for swapping them.

The study has one main workflow and three sub-workflows, each a Snakemake file:

| Workflow | File | What it does | Record run |
|---|---|---|---|
| Production | `Snakefile` | segmentation → B-rep → mesh → FEBio model → solve → results table | 13 min |
| Mesh convergence | `workflows/mesh_convergence.smk` | the same model at four mesh sizes; is the production mesh fine enough? | 37 min |
| Flexion | `workflows/flexion.smk` | the production mesh flexed from 0 to 90° under 200 N | 1 h 39 min |
| Joint mechanics | `workflows/joint_mechanics.smk` | ingests the specimen's robotic test data | 25 s |

```{toctree}
:maxdepth: 1

study-repo
production
provenance
mesh-convergence
flexion
joint-mechanics
```

You can read it without running anything. To run it, you need FEBio 4 (patched, for
flexion; {doc}`../adr/0020-grood-suntay-in-one-step`), about 10 GB of disk, and an hour or
two of a 24-core machine for everything.
