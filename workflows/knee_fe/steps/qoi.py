"""Quantities of interest: per-run extraction -> Parquet, then one Delta table."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import h5py
import numpy as np
import polars as pl

from biomech_sim_core.models import FileFormat, TableMeta
from biomech_sim_core.tables.delta import snapshot
from biomech_sim_core.workflow import ArtifactHandle, WorkflowContext, read_handles


def _summaries(h5: h5py.File, variables: set[str] | None) -> list[dict[str, Any]]:
    """Max/mean of every dataset at states/<n>/<kind>/<variable>/<region>.
    Vectors and tensors are reduced to their Euclidean norm per item."""
    rows = []
    states = h5.get("states")
    if not isinstance(states, h5py.Group):
        return rows
    for state_key in sorted(states, key=int):
        state = states[state_key]
        if not isinstance(state, h5py.Group):
            continue
        time = float(np.ravel(state.attrs.get("time", [np.nan]))[0])
        for kind in ("node_data", "element_data", "surface_data"):
            group = state.get(kind)
            if not isinstance(group, h5py.Group):
                continue
            for variable, regions in group.items():
                if (variables and variable not in variables) or not isinstance(regions, h5py.Group):
                    continue
                for region, ds in regions.items():
                    if not isinstance(ds, h5py.Dataset):
                        continue
                    data = np.asarray(ds)
                    mag = np.linalg.norm(data, axis=1) if data.ndim == 2 and data.shape[1] > 1 else data.ravel()
                    rows.append(
                        {
                            "state": int(state_key),
                            "time": time,
                            "kind": kind,
                            "variable": variable,
                            "region": region,
                            "max": float(np.max(mag)),
                            "mean": float(np.mean(mag)),
                            "n": int(mag.size),
                        }
                    )
    return rows


def extract(ctx: WorkflowContext, subject: str, hdf5_handle: Path, params: dict[str, Any], out: Path) -> None:
    src = ArtifactHandle.read(hdf5_handle).one("hdf5")
    tracker = ctx.tracker()
    with tracker.activity(
        "extract_qois",
        "postprocess",
        subject_id=ctx.subject_id(subject),
        parameters=params,
        code_ref=f"{__name__}:extract",
    ) as act:
        path = act.use(src, role="result")
        with h5py.File(path) as f:
            rows = _summaries(f, set(params.get("variables") or []) or None)
        df = pl.DataFrame(
            rows,
            schema={
                "state": pl.Int64,
                "time": pl.Float64,
                "kind": pl.String,
                "variable": pl.String,
                "region": pl.String,
                "max": pl.Float64,
                "mean": pl.Float64,
                "n": pl.Int64,
            },
        )
        df = df.with_columns(pl.lit(subject).alias("subject"))
        pq = act.workdir / "qois.parquet"
        df.write_parquet(pq)
        art = act.produce(
            pq,
            name="qois",
            format=FileFormat.PARQUET,
            metadata=TableMeta(n_rows=df.height, columns={k: str(v) for k, v in df.schema.items()}),
        )
    ArtifactHandle(activity_id=act.id, artifacts={"qois": art}).write(out)


def collect(ctx: WorkflowContext, qoi_handles: list[Path], table_name: str, out: Path) -> None:
    """Append every subject's QoIs to one Delta table, idempotently: rows from a QoI
    artifact already in the table are not appended twice. Records a manifest
    artifact pinning the resulting table version."""
    from deltalake import DeltaTable

    uri = str(Path(ctx.storage.delta_root) / table_name)
    tracker = ctx.tracker()
    with tracker.activity("collect_qois", "analysis", parameters={"table": table_name}, code_ref=f"{__name__}:collect") as act:
        present: set[str] = set()
        if (Path(uri) / "_delta_log").exists():
            present = set(pl.read_delta(uri, columns=["_artifact_id"])["_artifact_id"].to_list())
        new = []
        for h in read_handles(qoi_handles):
            art = h.one("qois")
            path = act.use(art, role=f"qois:{art.subject_id}")
            if str(art.id) in present:
                continue
            new.append(
                pl.read_parquet(path).with_columns(
                    pl.lit(str(art.generated_by)).alias("_activity_id"),
                    pl.lit(str(art.id)).alias("_artifact_id"),
                    pl.lit(str(art.subject_id)).alias("_subject_id"),
                )
            )
        if new:
            pl.concat(new).write_delta(uri, mode="append")
        _, meta = snapshot(uri, version=DeltaTable(uri).version())
        manifest = act.workdir / "table_manifest.json"
        manifest.write_text(json.dumps(meta.model_dump(mode="json"), indent=2))
        art = act.produce(manifest, name=f"{table_name}_snapshot", format=FileFormat.JSON, metadata=meta)
    ArtifactHandle(activity_id=act.id, artifacts={"table": art}).write(out)
