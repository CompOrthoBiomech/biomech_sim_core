# 1. The study repository

A study is a git repository of its own, generated from this repository's template
({doc}`../adr/0011-study-repos-from-template`). It holds only what is specific to the
study; everything generic comes from `biomech_sim_core`, pinned to a commit in its
`pyproject.toml`.

```text
knee_contact/
  Snakefile                    production workflow
  workflows/                   sub-workflows: mesh_convergence.smk, flexion.smk, joint_mechanics.smk
  config/
    config.yaml                subjects, labels, kneemesh and FEBio settings, QoIs
    mesh_convergence.yaml      refinement levels and the convergence criterion
    flexion.yaml               the flexion load case (overrides config.yaml's joint phases)
    joint_mechanics.yaml       where the robotic test export is, and its source
    remote.yaml                the machine FEBio runs on for profiles/remote
    cluster.yaml               storage and scratch paths for profiles/slurm
  profiles/                    Snakemake profiles: local, remote (FEBio over SSH), slurm (Slurm cluster)
  steps/model_definition.py    the FE model: the study's own science
  scripts/                     fetching the input data
  data/                        input data (not in git)
  handles/                     small JSON files pointing at results (not in git)
  .biomech_sim/                blobs, spool, results tables (not in git)
```

Two parts are the study's science and belong to its owner: the settings in
`config/` and the FE model in `steps/model_definition.py`. The model is a function,
`build_model`, that turns the meshes and the `febio.model` section of the config into a
pyfebio model. Everything else in the workflow (ingest, meshing, solving, results
tables) is a shared step from {mod}`biomech_sim_core.steps`.

## Configuration

`config/config.yaml` is commented throughout, recording why each setting has its
value. The parts that matter for this walkthrough:

`study`
: The study's slug (its stable id is derived from it, so it is never renamed), title,
  anatomical regions and data agreements. A study touching the head or neck must record
  a facial re-identification review ({doc}`../adr/0006-privacy-zones`).

`subjects`
: One subject, `knee001`: the oks003 segmentation, given as a folder of masks and
  which file supplies each structure, plus the source (URL, version, licence) recorded
  with the ingest.

`kneemesh`
: B-rep and mesh settings for each structure: hexahedral cartilage at 0.7 mm, graded
  to half that at the rim; menisci at 0.5 mm; rigid triangulated bone shells. It also sets
  the quality floor every mesh must clear ({doc}`../adr/0024-mesh-quality-gate`).

`febio`
: The executable, units, and `model`: materials, ligaments, contact, and the joint's
  load phases, all passed to `build_model`.

`qoi`
: The quantities extracted from each result into the study's results table.

## Getting the data

The segmentation is public (Open Knee(s) on SimTK, anonymous Subversion):

```bash
cd workflows/knee_contact
uv sync
scripts/fetch_oks003_segmentation.sh          # ~7 GB of masks into data/knee001/simtk_segmentation
```

The robotic test export needs a free SimTK login; see
[Joint mechanics](joint-mechanics.md).

## Profiles: where steps run

The same workflow runs in three places, chosen by the Snakemake profile:

| Profile | Runs | Use |
|---|---|---|
| `profiles/local` | everything on this machine | a workstation with FEBio |
| `profiles/remote` | FEBio solves on another machine over SSH, the rest here | a larger solver machine ({doc}`../adr/0018-remote-solves-over-ssh`) |
| `profiles/slurm` | every step as a Slurm job | an HPC cluster; compute nodes need no database ({doc}`../adr/0008-storage-and-hpc`) |

Site details (partition, account, storage paths, the solver machine's address) stay out
of the study repo: see {doc}`../site`.

The record run used `profiles/remote`, with FEBio on a 24-core workstation.
