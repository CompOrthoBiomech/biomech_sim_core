"""pyfebio / FEBio stages: build .feb, run FEBio, convert .xplt -> HDF5."""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import h5py
from pyfebio import xplt
from pyfebio.model import Model

from ..capture import probe_tool
from ..models import (
    FileFormat,
    LogMeta,
    MeshMeta,
    ModelDefinitionMeta,
    SimulationResultMeta,
    SolverRef,
    ToolVersion,
    UnitSystem,
)
from ..remote import RemoteRunner, run_job
from ..workflow import ArtifactHandle, WorkflowContext

#: The study's FE model: `build(mesh_paths, params) -> pyfebio Model`, where
#: mesh_paths maps structure name -> mesh file and params is `febio.model`.
ModelBuilder = Callable[[dict[str, Path], dict[str, Any]], Model]


def build_model(
    ctx: WorkflowContext,
    subject: str,
    mesh_handle: Path,
    febio_cfg: dict[str, Any],
    out: Path,
    build: ModelBuilder,
    motion_handle: Path | None = None,
) -> None:
    """Build the .feb with the study's `build` function (recorded as the code_ref).
    `motion_handle` (`verification.rigid_motion`): its paths are passed to `build` as
    `params["prescribed_motion"]`, {body: {time: [...], axis: [...]}}."""
    meshes = ArtifactHandle.read(mesh_handle).artifacts
    params = febio_cfg["model"]
    units = UnitSystem.model_validate(febio_cfg["units"])
    tracker = ctx.tracker()
    with tracker.activity(
        "build_febio_model",
        "model_build",
        subject_id=ctx.subject_id(subject),
        parameters={"model": params, "units": units.model_dump()},
        code_ref=f"{build.__module__}:{getattr(build, '__qualname__', type(build).__qualname__)}",
    ) as act:
        paths = {s: act.use(a, role=f"mesh:{s}") for s, a in meshes.items() if s != "assembled"}
        if motion_handle is not None:
            motion = json.loads(act.use(ArtifactHandle.read(motion_handle).one("motion"), role="prescribed_motion").read_text())
            params = {**params, "prescribed_motion": motion["bodies"]}
        mesh_metas = [a.metadata for a in meshes.values() if isinstance(a.metadata, MeshMeta)]
        frames = {m.frame for m in mesh_metas}
        model = build(paths, params)
        feb_path = act.workdir / "model.feb"
        model.save(feb_path)
        art = act.produce(
            feb_path,
            name="febio_model",
            format=FileFormat.FEBIO_FEB,
            metadata=ModelDefinitionMeta(
                solver=SolverRef(name="febio", version=febio_cfg.get("version", "unknown")),
                units=units,
                analysis_type=params.get("analysis_type"),
                summary={"structures": [*sorted(paths)], "febio_spec": model.version},
                frame=frames.pop() if len(frames) == 1 else None,
                contains_facial_surface=any(m.contains_facial_surface for m in mesh_metas),
            ),
        )
    ArtifactHandle(activity_id=act.id, artifacts={"model": art}).write(out)


_VERSION = re.compile(r"version\s+(\d+\.\d+(?:\.\d+)?)", re.IGNORECASE)
_TERMINATION = r"\s+T\s*E\s*R\s*M\s*I\s*N\s*A\s*T\s*I\s*O\s*N"
_NORMAL = re.compile(r"N\s*O\s*R\s*M\s*A\s*L" + _TERMINATION)
#: FEBio ends its log with one of these, also when it gives up; not if it is killed or crashes.
_ENDED = re.compile(r"(N\s*O\s*R\s*M\s*A\s*L|E\s*R\s*R\s*O\s*R)" + _TERMINATION)


def _solve_locally(tool: ToolVersion, feb: Path, xplt_path: Path, log_path: Path, threads: int, extra_args: list[str]) -> tuple[int, str]:
    """(exit code, stdout + stderr)"""
    assert tool.path is not None  # probe_tool always records the resolved path
    proc = subprocess.run(
        [tool.path, "-i", str(feb), "-p", str(xplt_path), "-o", str(log_path), "-silent", *extra_args],
        check=False,  # non-zero exit = non-convergence; handled by the caller
        cwd=log_path.parent,
        env={**os.environ, "OMP_NUM_THREADS": str(threads)},
        capture_output=True,
        text=True,
    )
    return proc.returncode, proc.stdout + proc.stderr


def run(
    ctx: WorkflowContext,
    subject: str,
    model_handle: Path,
    febio_cfg: dict[str, Any],
    threads: int,
    out: Path,
) -> None:
    """Run FEBio, here or on the config's `remote_febio` machine (ADR-0018).
    Non-convergence is a *successful* activity with converged=False. The activity fails,
    without its partial plot file, if FEBio did not get to end by itself (stopped, killed,
    crashed) or wrote no plot file (it could not start)."""
    model = ArtifactHandle.read(model_handle).one("model")
    extra_args = [str(a) for a in febio_cfg.get("extra_args", [])]
    parameters: dict[str, Any] = {"threads": threads, "extra_args": extra_args}
    version = febio_cfg.get("version", "unknown")
    remote = RemoteRunner(ctx.remote_febio) if ctx.remote_febio else None
    if remote is None:
        tool = probe_tool("febio4", febio_cfg["executable"], version=version)
    else:
        remote.check_privacy(model.phi_level)
        tool, machine = remote.probe("febio4", version=version)
        parameters["remote"] = machine.model_dump(mode="json")
    tracker = ctx.tracker(tools=[tool])
    with tracker.activity(
        "run_febio",
        "simulation",
        subject_id=ctx.subject_id(subject),
        parameters=parameters,
        code_ref=f"{__name__}:run",
    ) as act:
        feb_path = act.use(model, role="model")
        xplt_path, log_path = act.workdir / "run.xplt", act.workdir / "run.log"
        if remote is None:
            returncode, output = _solve_locally(tool, feb_path, xplt_path, log_path, threads, extra_args)
        else:
            result = run_job(
                remote.config,
                f"run_febio-{act.id}",
                tool,
                ["-i", "model.feb", "-p", "run.xplt", "-o", "run.log", "-silent", *extra_args],
                inputs={"model.feb": feb_path},
                outputs={"run.xplt": xplt_path, "run.log": log_path},
                env={"OMP_NUM_THREADS": str(threads)},
            )
            returncode, output = result.returncode, result.output
        if not log_path.exists():
            log_path.write_text(output)
        log_text = log_path.read_text(errors="replace")
        log = act.produce(log_path, name="febio_log", format=FileFormat.TEXT, metadata=LogMeta(stream="solver"))
        if not xplt_path.exists():
            raise RuntimeError(f"FEBio produced no plot file (exit {returncode}); see log")
        if not _ENDED.search(log_text):
            raise RuntimeError(f"FEBio was stopped or crashed before it finished (exit {returncode}); see log")
        version = m.group(1) if (m := _VERSION.search(log_text)) else tool.version
        meta_in = model.metadata
        if not isinstance(meta_in, ModelDefinitionMeta):
            raise TypeError(f"expected a model_definition artifact, got kind={meta_in.kind!r}")
        result_art = act.produce(
            xplt_path,
            name="febio_result",
            format=FileFormat.FEBIO_XPLT,
            metadata=SimulationResultMeta(
                solver=SolverRef(name="febio", version=version),
                units=meta_in.units,
                converged=returncode == 0 and bool(_NORMAL.search(log_text)),
                frame=meta_in.frame,
                contains_facial_surface=meta_in.contains_facial_surface,
            ),
        )
    ArtifactHandle(activity_id=act.id, artifacts={"xplt": result_art, "log": log}).write(out)


def convert(ctx: WorkflowContext, subject: str, run_handle: Path, out: Path) -> None:
    """pyfebio xplt -> HDF5 (analysis copy). See ADR-0010 for what it preserves."""
    raw = ArtifactHandle.read(run_handle).one("xplt")
    tracker = ctx.tracker()
    with tracker.activity(
        "xplt_to_hdf5",
        "conversion",
        subject_id=ctx.subject_id(subject),
        code_ref="pyfebio.xplt:to_hdf5",
    ) as act:
        src = act.use(raw, role="raw_result")
        dst = act.workdir / "run.hdf5"
        xplt.to_hdf5(src, dst)
        with h5py.File(dst) as f:
            states = f.get("states")
            n_states = len(states) if isinstance(states, h5py.Group) else 0
        result = act.produce(
            dst,
            name="febio_result_hdf5",
            format=FileFormat.HDF5,
            metadata=raw.metadata.model_copy(update={"n_time_steps": n_states}),
        )
    ArtifactHandle(activity_id=act.id, artifacts={"hdf5": result}).write(out)
