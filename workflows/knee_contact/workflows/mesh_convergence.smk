# Mesh convergence (V&V40 calculation verification; ADR-0007, ADR-0012).
#
# Meshes every subject at each refinement level in config/mesh_convergence.yaml, builds,
# runs and converts each level exactly like the production workflow (same study model,
# same FEBio settings), then compares the levels' stress, strain and contact-pressure
# fields on the finest mesh (pointwise RMS change; ADR-0017). Changing only the
# comparison settings re-runs only the comparison, not FEBio.
# Run from the study root - it shares the study's config, data, blob store and spool,
# and reuses the production workflow's segmentation and B-rep handles:
#
#   uv run snakemake -s workflows/mesh_convergence.smk --profile profiles/local -n
#   uv run snakemake -s workflows/mesh_convergence.smk --profile profiles/kamiak
#
# Runs are recorded as workflow "<workflow_name>_mesh_convergence" and the comparison
# as a `verification` activity per subject.

import sys
from pathlib import Path

ROOT = Path(workflow.basedir).parent
sys.path.insert(0, str(ROOT))  # make the study's steps/ importable in every job

from biomech_sim_core.steps import febio, geometry, ingest, verification
from biomech_sim_core.workflow import WorkflowContext, deep_merge
from steps import model_definition


configfile: "config/config.yaml"
configfile: "config/mesh_convergence.yaml"


CTX = WorkflowContext.from_config(config, workflow_name=f"{config['workflow_name']}_mesh_convergence", repo=ROOT)
SUBJECTS = list(config["subjects"])
MC = config["mesh_convergence"]
LEVELS = list(MC["levels"])  # coarse -> fine
H = config.get("handles_dir", "handles")
L = f"{H}/mesh_convergence/{{subject}}/{{level}}"


wildcard_constraints:
    subject="[^/]+",
    level="|".join(LEVELS),


def subject_cfg(w):
    return config["subjects"][w.subject]


onstart:
    run_id = CTX.register_run(config["subjects"], purpose="verification")
    print(f"biomech_sim_core: workflow run {run_id}; spool -> {CTX.storage.spool_dir}")


onsuccess:
    print(f"Done. Summaries: {H}/mesh_convergence/<subject>/mesh_convergence.json")


rule all:
    input:
        expand(f"{H}/mesh_convergence/{{subject}}/mesh_convergence.json", subject=SUBJECTS),


# Same as the production workflow (same outputs): reused if it already ran.
rule ingest_segmentation:
    input:
        lambda w: subject_cfg(w)["segmentation"],
    output:
        f"{H}/{{subject}}/segmentation.json",
    params:
        labels=lambda w: subject_cfg(w).get("labels", config["labels"]),
        source=lambda w: subject_cfg(w)["source"],
    localrule: True
    run:
        ingest.segmentation(CTX, wildcards.subject, Path(input[0]), dict(params.labels),
                            dict(params.source), Path(output[0]))


rule kneemesh_brep:
    input:
        f"{H}/{{subject}}/segmentation.json",
    output:
        f"{H}/{{subject}}/brep.json",
    params:
        kneemesh=config["kneemesh"]["brep"],
    run:
        geometry.brep(CTX, wildcards.subject, Path(input[0]), dict(params.kneemesh),
                      Path(output[0]))


# Per refinement level: kneemesh.mesh with the level's overrides.
rule kneemesh_mesh:
    input:
        f"{H}/{{subject}}/brep.json",
    output:
        f"{L}/mesh.json",
    params:
        kneemesh=lambda w: deep_merge(config["kneemesh"]["mesh"], MC["levels"][w.level]),
    run:
        geometry.mesh(CTX, wildcards.subject, Path(input[0]), dict(params.kneemesh),
                      Path(output[0]))


rule build_febio_model:
    input:
        f"{L}/mesh.json",
    output:
        f"{L}/model.json",
    params:
        febio=config["febio"],
    run:
        febio.build_model(CTX, wildcards.subject, Path(input[0]), dict(params.febio),
                          Path(output[0]), build=model_definition.build_model)


rule run_febio:
    input:
        f"{L}/model.json",
    output:
        f"{L}/run.json",
    params:
        febio=config["febio"],
    threads: 4
    run:
        febio.run(CTX, wildcards.subject, Path(input[0]), dict(params.febio), threads,
                  Path(output[0]))


rule xplt_to_hdf5:
    input:
        f"{L}/run.json",
    output:
        f"{L}/hdf5.json",
    run:
        febio.convert(CTX, wildcards.subject, Path(input[0]), Path(output[0]))


rule mesh_convergence:
    input:
        meshes=expand(f"{L}/mesh.json", level=LEVELS, allow_missing=True),
        results=expand(f"{L}/hdf5.json", level=LEVELS, allow_missing=True),
    output:
        f"{H}/mesh_convergence/{{subject}}/mesh_convergence.json",
    params:
        mesh_convergence=MC,
    localrule: True
    run:
        verification.mesh_convergence(CTX, wildcards.subject, [Path(p) for p in input.meshes],
                                      [Path(p) for p in input.results], dict(params.mesh_convergence),
                                      Path(output[0]))
