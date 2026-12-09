# Joint-mechanics ingest (on request only; the production workflow does not run it).
#
# Each subject's simVITRO export (config/joint_mechanics.yaml) is kept whole and its
# tibiofemoral trials and configuration are converted (biomech_sim_core.steps.ingest.
# joint_mechanics; ADR-0022). Run from the study root:
#
#   uv run snakemake -s workflows/joint_mechanics.smk --profile profiles/local
#
# Runs are recorded as workflow "<workflow_name>_joint_mechanics". Outputs:
# handles/<subject>/joint_mechanics.json.

import sys
from pathlib import Path

ROOT = Path(workflow.basedir).parent
sys.path.insert(0, str(ROOT))

from biomech_sim_core.steps import ingest
from biomech_sim_core.workflow import WorkflowContext


configfile: "config/config.yaml"
configfile: "config/joint_mechanics.yaml"


CTX = WorkflowContext.from_config(config, workflow_name=f"{config['workflow_name']}_joint_mechanics", repo=ROOT)
CTX.prepare()  # after an aborted run: start from the results before it (ADR-0019)
JM = config["joint_mechanics"]
H = config.get("handles_dir", "handles")


wildcard_constraints:
    subject="[^/]+",


onstart:
    run_id = CTX.register_run({s: config["subjects"][s] for s in JM})
    print(f"biomech_sim_core: workflow run {run_id}; spool -> {CTX.storage.spool_dir}")


onsuccess:
    CTX.end_run(success=True)


onerror:
    CTX.end_run(success=False)


rule all:
    input:
        expand(f"{H}/{{subject}}/joint_mechanics.json", subject=list(JM)),


# No file inputs: the export is archived and immutable, and its local copy may be
# discarded after ingest; the parameters decide re-runs.
rule ingest_joint_mechanics:
    output:
        f"{H}/{{subject}}/joint_mechanics.json",
    params:
        jm=lambda w: JM[w.subject],
    localrule: True
    run:
        ingest.joint_mechanics(CTX, wildcards.subject, Path(params.jm["path"]).expanduser(),
                               params.jm["specimen"], dict(params.jm["source"]), Path(output[0]))
