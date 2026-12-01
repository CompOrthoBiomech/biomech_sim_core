"""pyfebio / FEBio stages: build .feb, run FEBio, convert .xplt -> HDF5."""

from __future__ import annotations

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
    ModelDefinitionMeta,
    SimulationResultMeta,
    SolverRef,
    UnitSystem,
)
from ..workflow import ArtifactHandle, WorkflowContext

#: The study's FE model: `build(mesh_paths, params) -> pyfebio Model`, where
#: mesh_paths maps structure name -> mesh file and params is `febio.model`.
ModelBuilder = Callable[[dict[str, Path], dict[str, Any]], Model]


def build_model(ctx: WorkflowContext, subject: str, mesh_handle: Path, febio_cfg: dict[str, Any], out: Path, build: ModelBuilder) -> None:
    """Build the .feb with the study's `build` function (recorded as the code_ref)."""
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
            ),
        )
    ArtifactHandle(activity_id=act.id, artifacts={"model": art}).write(out)


_VERSION = re.compile(r"version\s+(\d+\.\d+(?:\.\d+)?)", re.IGNORECASE)
_NORMAL = re.compile(r"N\s*O\s*R\s*M\s*A\s*L\s+T\s*E\s*R\s*M\s*I\s*N\s*A\s*T\s*I\s*O\s*N")


def run(
    ctx: WorkflowContext,
    subject: str,
    model_handle: Path,
    febio_cfg: dict[str, Any],
    threads: int,
    out: Path,
) -> None:
    """Run FEBio. Non-convergence is a *successful* activity with converged=False;
    a missing plot file (FEBio could not start) fails the activity."""
    model = ArtifactHandle.read(model_handle).one("model")
    tool = probe_tool("febio4", febio_cfg["executable"], version=febio_cfg.get("version", "unknown"))
    assert tool.path is not None  # probe_tool always records the resolved path
    tracker = ctx.tracker(tools=[tool])
    with tracker.activity(
        "run_febio",
        "simulation",
        subject_id=ctx.subject_id(subject),
        parameters={"threads": threads, "extra_args": febio_cfg.get("extra_args", [])},
        code_ref=f"{__name__}:run",
    ) as act:
        feb_path = act.use(model, role="model")
        xplt_path, log_path = act.workdir / "run.xplt", act.workdir / "run.log"
        env = {**os.environ, "OMP_NUM_THREADS": str(threads)}
        proc = subprocess.run(
            [
                tool.path,
                "-i",
                str(feb_path),
                "-p",
                str(xplt_path),
                "-o",
                str(log_path),
                "-silent",
                *febio_cfg.get("extra_args", []),
            ],
            check=False,  # non-zero exit = non-convergence; handled below
            cwd=act.workdir,
            env=env,
            capture_output=True,
            text=True,
        )
        log_text = log_path.read_text(errors="replace") if log_path.exists() else proc.stdout
        if not log_path.exists():
            log_path.write_text(proc.stdout + proc.stderr)
        log = act.produce(log_path, name="febio_log", format=FileFormat.TEXT, metadata=LogMeta(stream="solver"))
        if not xplt_path.exists():
            raise RuntimeError(f"FEBio produced no plot file (exit {proc.returncode}); see log")
        version = m.group(1) if (m := _VERSION.search(log_text)) else tool.version
        meta_in = model.metadata
        if not isinstance(meta_in, ModelDefinitionMeta):
            raise TypeError(f"expected a model_definition artifact, got kind={meta_in.kind!r}")
        result = act.produce(
            xplt_path,
            name="febio_result",
            format=FileFormat.FEBIO_XPLT,
            metadata=SimulationResultMeta(
                solver=SolverRef(name="febio", version=version),
                units=meta_in.units,
                converged=proc.returncode == 0 and bool(_NORMAL.search(log_text)),
            ),
        )
    ArtifactHandle(activity_id=act.id, artifacts={"xplt": result, "log": log}).write(out)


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
