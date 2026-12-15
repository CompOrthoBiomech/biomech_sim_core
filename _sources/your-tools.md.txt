# Using your own tools

The reference studies segment with existing masks, mesh with
[kneemesh](https://github.com/CompOrthoBiomech/kneemesh) and solve with
[FEBio](https://febio.org) through [pyfebio](https://github.com/febiosoftware/pyfebio).
Those are examples, not requirements. biomech_sim_core records *steps* and the *files*
they use and make; it does not care which program does the work. Any step can be done
by another tool:

| Step | In the reference studies | Could just as well be |
|---|---|---|
| Segmentation | archived masks, imported losslessly | 3D Slicer, a deep-learning model, manual edits |
| Geometry and meshing | kneemesh | gmsh, TetGen, a CAD package's mesher, your own scripts |
| Model definition | pyfebio, in the study's `model_definition.py` | an input deck written by any script or template |
| Solving | FEBio | Abaqus, an in-house solver, a musculoskeletal or rigid-body code, a GPU physics engine |
| Results | quantities of interest extracted to a table | any post-processing that writes files or rows |

You can also mix: mesh with one tool, solve with another, and compare two solvers on
the same meshes in one study.

## What "coherent" means

A step can use any tool as long as what it hands on makes sense to the next step:

- **The file formats match.** If your solver reads Abaqus `.inp`, the step before it
  must write `.inp` (or your step converts).
- **Units and coordinate frames are explicit.** Each spatial or physical artifact
  records its unit system and frame. A mesh in metres handed to a model expecting
  millimetres is the classic silent error; recording them makes it visible.
- **The kind of each artifact is right**: an image, a segmentation, a mesh, a model
  definition, a simulation result, a table, a log, or `other` with a description. The
  kind decides what is recorded about it and what the dashboard can show.

## Adding a step

A step is a plain Python function. It opens an *activity*, declares the files it uses,
runs the tool, and stores what the tool made. For a command-line solver:

```python
import subprocess
from pathlib import Path
from typing import Any

from biomech_sim_core.models import FileFormat, SimulationResultMeta, SolverRef, ToolVersion
from biomech_sim_core.workflow import ArtifactHandle, WorkflowContext


def run_mysolver(ctx: WorkflowContext, subject: str, model_handle: Path, params: dict[str, Any], out: Path) -> None:
    model = ArtifactHandle.read(model_handle).one("model")
    tracker = ctx.tracker(tools=[ToolVersion(name="mysolver", version="2.1")])
    with tracker.activity(
        "run_mysolver",
        "simulation",
        subject_id=ctx.subject_id(subject),
        parameters=params,
        code_ref=f"{__name__}:run_mysolver",
    ) as act:
        model_path = act.use(model, role="model")  # a read-only copy, in the step's work folder
        subprocess.run(["mysolver", str(model_path), "-o", "result.h5"], cwd=act.workdir, check=True)
        result = act.produce(
            act.workdir / "result.h5",
            name="result",
            format=FileFormat.HDF5,
            metadata=SimulationResultMeta(solver=SolverRef(name="other", version="2.1"), converged=True),
        )
    ArtifactHandle(activity_id=act.id, artifacts={"result": result}).write(out)
```

And in the study's `Snakefile`, a rule that calls it:

```python
rule run_mysolver:
    input:
        f"{H}/{{subject}}/model.json",
    output:
        f"{H}/{{subject}}/result.json",
    params:
        solver=config["mysolver"],
    run:
        run_mysolver(CTX, wildcards.subject, Path(input[0]), dict(params.solver), Path(output[0]))
```

That is all the bookkeeping there is. If the tool fails, the step is recorded as
failed (with its log, if you store one) and nothing half-finished is used. The output
`result.json` is a small *handle* that tells the next step which artifact to read; the
result itself is in the blob store.

Where the code goes:

- Science specific to one study (its model, its loads) lives in the study's own
  `steps/` folder.
- A step that several studies share belongs in `biomech_sim_core.steps`, next to
  the kneemesh and FEBio ones, which are worth reading as fuller examples:
  `steps/geometry.py` (meshing) and `steps/febio.py` (building, running and
  converting a model).

If a kind of artifact keeps coming up that the built-in kinds don't describe well,
add a proper kind for it (a model in `models/artifact.py`, the value in
`catalog/schema.sql`, and a test) rather than using `other` indefinitely. File formats
are listed in `FileFormat`; {doc}`adr/0005-canonical-file-formats` says which are
preferred for long-term storage.
