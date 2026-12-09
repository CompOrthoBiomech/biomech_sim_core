# Flexion to 90 deg (on request only; the production workflow does not run it).
#
# The production mesh, solved with the joint phases and plot variables in
# config/flexion.yaml (deep-merged into config.yaml's `febio`), then converted and
# summarised like production into its own QoI table. Run from the study root - it shares
# the study's config, data, blob store and spool, and reuses the production workflow's
# segmentation, B-rep and mesh handles (same rules, same outputs), so only the build and
# the solve are new:
#
#   uv run snakemake -s workflows/flexion.smk --profile profiles/remote -n
#   uv run snakemake -s workflows/flexion.smk --profile profiles/remote
#
# Runs are recorded as workflow "<workflow_name>_flexion". Outputs: handles/flexion/<subject>/.

import sys
from pathlib import Path

ROOT = Path(workflow.basedir).parent
sys.path.insert(0, str(ROOT))  # make the study's steps/ importable in every job

from biomech_sim_core.steps import febio, geometry, ingest, qoi
from biomech_sim_core.workflow import WorkflowContext, deep_merge
from steps import model_definition


configfile: "config/config.yaml"
configfile: "config/flexion.yaml"


CTX = WorkflowContext.from_config(config, workflow_name=f"{config['workflow_name']}_flexion", repo=ROOT)
CTX.prepare()  # after an aborted run: start from the results before it (ADR-0019)
SUBJECTS = list(config["subjects"])
FLEX = config["flexion"]
FEBIO = deep_merge(config["febio"], FLEX["febio"])
H = config.get("handles_dir", "handles")
F = f"{H}/flexion/{{subject}}"


wildcard_constraints:
    subject="[^/]+",


def subject_cfg(w):
    return config["subjects"][w.subject]


onstart:
    run_id = CTX.register_run(config["subjects"])
    print(f"biomech_sim_core: workflow run {run_id}; spool -> {CTX.storage.spool_dir}")


onsuccess:
    CTX.end_run(success=True)
    print(f"Done. Results: {H}/flexion/<subject>/hdf5.json; QoIs: {H}/flexion/qoi_table.json")


onerror:  # a step failed, or the run was stopped (Ctrl-C)
    CTX.end_run(success=False)


rule all:
    input:
        f"{H}/flexion/qoi_table.json",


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


rule kneemesh_mesh:
    input:
        f"{H}/{{subject}}/brep.json",
    output:
        f"{H}/{{subject}}/mesh.json",
    params:
        kneemesh=config["kneemesh"]["mesh"],
    run:
        geometry.mesh(CTX, wildcards.subject, Path(input[0]), dict(params.kneemesh),
                      Path(output[0]))


# Flexion: the production mesh with the flexion FEBio settings.
rule build_febio_model:
    input:
        f"{H}/{{subject}}/mesh.json",
    output:
        f"{F}/model.json",
    params:
        febio=FEBIO,
    run:
        febio.build_model(CTX, wildcards.subject, Path(input[0]), dict(params.febio),
                          Path(output[0]), build=model_definition.build_model)


rule run_febio:
    input:
        f"{F}/model.json",
    output:
        f"{F}/run.json",
    params:
        febio=FEBIO,
    threads: 4
    run:
        febio.run(CTX, wildcards.subject, Path(input[0]), dict(params.febio), threads,
                  Path(output[0]))


rule xplt_to_hdf5:
    input:
        f"{F}/run.json",
    output:
        f"{F}/hdf5.json",
    run:
        febio.convert(CTX, wildcards.subject, Path(input[0]), Path(output[0]))


rule extract_qois:
    input:
        f"{F}/hdf5.json",
    output:
        f"{F}/qois.json",
    params:
        qoi=deep_merge(config["qoi"], FLEX["qoi"]),
    run:
        qoi.extract(CTX, wildcards.subject, Path(input[0]), dict(params.qoi), Path(output[0]))


rule collect_qois:
    input:
        expand(f"{F}/qois.json", subject=SUBJECTS),
    output:
        f"{H}/flexion/qoi_table.json",
    params:
        table=FLEX["qoi"]["table"],
    localrule: True
    run:
        qoi.collect(CTX, [Path(p) for p in input], params.table, Path(output[0]))
