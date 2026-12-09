# Mesh convergence (V&V40 calculation verification; ADR-0007, ADR-0012).
#
# Meshes every subject at each refinement level in config/mesh_convergence.yaml, builds,
# runs and converts each level exactly like the production workflow (same study model,
# same FEBio settings), then compares the levels' stress, strain and contact-pressure
# fields on the finest mesh (pointwise RMS change; ADR-0017). Changing only the
# comparison settings re-runs only the comparison, not FEBio.
#
# With mesh_convergence.replay (a rigid body settles freely), every coarser level is
# solved a second time in <level>/replay, following the finest level's path, and those
# solves are compared; the free ones give each level's settled position.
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
CTX.prepare()  # after an aborted run: start from the results before it (ADR-0019)
SUBJECTS = list(config["subjects"])
MC = config["mesh_convergence"]
LEVELS = list(MC["levels"])  # coarse -> fine
H = config.get("handles_dir", "handles")
S = f"{H}/mesh_convergence/{{subject}}"
L = f"{S}/{{level}}"
R = f"{S}/{{run}}"  # a solve: <level>, or <level>/replay
REPLAY = MC.get("replay") or {}
COMPARED = [f"{lv}/replay" if REPLAY and lv != LEVELS[-1] else lv for lv in LEVELS]


wildcard_constraints:
    subject="[^/]+",
    level="|".join(LEVELS),
    run="(" + "|".join(LEVELS) + ")(/replay)?",


def subject_cfg(w):
    return config["subjects"][w.subject]


onstart:
    run_id = CTX.register_run(config["subjects"], purpose="verification")
    print(f"biomech_sim_core: workflow run {run_id}; spool -> {CTX.storage.spool_dir}")


onsuccess:
    CTX.end_run(success=True)
    print(f"Done. Summaries: {H}/mesh_convergence/<subject>/mesh_convergence.json")


onerror:  # a step failed, or the run was stopped (Ctrl-C)
    CTX.end_run(success=False)


rule all:
    input:
        expand(f"{H}/mesh_convergence/{{subject}}/mesh_convergence.json", subject=SUBJECTS),


# Same as the production workflow (same outputs): reused if it already ran.
# segmentation: a multi-label image, or {masks: <folder>, compose: {structure: file}} -
# a folder of single-structure masks (e.g. an archive's), ingested losslessly and
# composed into the label map (ADR-0022).
rule ingest_segmentation:
    input:
        lambda w: ingest.segmentation_inputs(subject_cfg(w)["segmentation"]),
    output:
        f"{H}/{{subject}}/segmentation.json",
    params:
        segmentation=lambda w: subject_cfg(w)["segmentation"],
        labels=lambda w: subject_cfg(w).get("labels", config["labels"]),
        source=lambda w: subject_cfg(w)["source"],
    localrule: True
    run:
        ingest.subject_segmentation(CTX, wildcards.subject, params.segmentation, dict(params.labels),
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


# The finest level's path along the replayed axes, and the coarser levels following it.
rule rigid_motion:
    input:
        f"{S}/{LEVELS[-1]}/hdf5.json",
    output:
        f"{S}/rigid_motion.json",
    params:
        replay=REPLAY,
    localrule: True
    run:
        verification.rigid_motion(CTX, wildcards.subject, Path(input[0]), dict(params.replay),
                                  Path(output[0]))


rule build_replay_model:
    input:
        mesh=f"{L}/mesh.json",
        motion=f"{S}/rigid_motion.json",
    output:
        f"{L}/replay/model.json",
    params:
        febio=config["febio"],
    run:
        febio.build_model(CTX, wildcards.subject, Path(input.mesh), dict(params.febio),
                          Path(output[0]), build=model_definition.build_model,
                          motion_handle=Path(input.motion))


rule run_febio:
    input:
        f"{R}/model.json",
    output:
        f"{R}/run.json",
    params:
        febio=config["febio"],
    threads: 4
    run:
        febio.run(CTX, wildcards.subject, Path(input[0]), dict(params.febio), threads,
                  Path(output[0]))


rule xplt_to_hdf5:
    input:
        f"{R}/run.json",
    output:
        f"{R}/hdf5.json",
    run:
        febio.convert(CTX, wildcards.subject, Path(input[0]), Path(output[0]))


rule mesh_convergence:
    input:
        results=expand(f"{R}/hdf5.json", run=COMPARED, allow_missing=True),
        settled=expand(f"{L}/hdf5.json", level=LEVELS, allow_missing=True) if REPLAY else [],
    output:
        f"{H}/mesh_convergence/{{subject}}/mesh_convergence.json",
    params:
        mesh_convergence=MC,
    localrule: True
    run:
        verification.mesh_convergence(CTX, wildcards.subject, [Path(p) for p in input.results],
                                      dict(params.mesh_convergence), Path(output[0]),
                                      [Path(p) for p in input.settled] or None)
