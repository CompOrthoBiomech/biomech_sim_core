"""V&V40 calculation verification: mesh convergence (ADR-0007, ADR-0012).

One subject is meshed at several refinement levels (coarse -> fine), each level is
built, solved and converted exactly like the production model, and
`mesh_convergence` compares the levels' quantities of interest. It is a
`verification` activity whose inputs are every level's meshes and results, so a
`CredibilityEvidence` record can point straight at it.

Default QoIs are tail statistics of principal values of symmetric tensors in FEBio's
plot file (per element, per domain), for both Cauchy stress and Green-Lagrange strain:

  * the 1st (largest) principal value's upper tail - tension
  * the 3rd (smallest) principal value's lower tail - compression

each as the 99th and 95th percentile ("max_p99" = exceeded by 1% of the domain's
elements; "min_p99" = the 1st percentile), plus the single-element peak (max / min).
Peaks are reported but not assessed by default: at contact edges, rigid attachments
and other stress concentrations they grow with refinement and need not converge even
when the model does. Percentiles are over elements, not volume-weighted, so they
assume roughly uniform element sizes within a domain.

Meniscal horns: `horn_exclusion` leaves out each listed meniscus's elements within
`fraction` of the horn-to-horn arc length of either horn end, measured along each
element's own circumferential chord of the structured hex mesh
(`biomech_sim_core.knee.meniscus`). The horn attachments (rigid ties to fixed points)
and the posterior horn's kink concentrate stress there; those values depend on the
attachment idealisation, not on the discretization of the rest of the meniscus.

Initialization steps: when earlier steps only set the model up (distraction,
displacement-controlled positioning that resolves segmentation overclosure), their
stresses depend on how the overlapping surfaces are faceted and need not converge,
while the response to the actual load does. `baseline_time` (e.g. the load step's
start) subtracts each element's tensor at that time before principal values are
taken, so the QoIs measure only the load step. The increments are tensor
differences: for Green-Lagrange strain both lie in the reference frame; for Cauchy
stress both are spatial, which is fine while the rotations between the two times
stay small (a load step on an already-seated joint).

Element counts (`n_elements`) are the domain sizes in the result file; `n_items` is
how many of them a QoI was computed over (after horn exclusion).

FEBio writes symmetric tensors (`mat3fs`) as six components in the order
xx, yy, zz, xy, yz, xz; pyfebio's HDF5 keeps that order (shape (n_items, 6)).

Criterion: for each assessed QoI, region and time point, the relative change from a
level to the next finer one, |q_finer - q| / |q_finer|, must be <= `tolerance`. A level
passes when all its assessed QoIs do. The production level (the mesh the study actually uses) is
"converged" when it passes and every level's FEBio run terminated normally. The
relative difference to the finest level is reported as well. Values with
|q_finer| <= `abs_floor` (e.g. rigid or unloaded domains) are not assessed.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal

import h5py
import numpy as np
import polars as pl
from pydantic import Field, JsonValue, model_validator

from ..knee.meniscus import near_horns
from ..models import FileFormat, GenericMeta, SimulationResultMeta, TableMeta, UnitSystem
from ..models.common import BioSimModel
from ..workflow import ArtifactHandle, WorkflowContext, read_handles


class PrincipalMetric(BioSimModel):
    """A tail statistic over all items of a domain of one principal value of a
    symmetric tensor plot variable."""

    variable: str  # FEBio plot variable, e.g. "stress" (Cauchy), "Lagrange strain" (Green-Lagrange)
    principal: Literal[1, 2, 3]  # 1 = largest, 3 = smallest
    statistic: Literal["max", "min"]  # which tail
    #: None = the single-item extreme. q in (50, 100) = the q-th percentile for "max",
    #: the (100 - q)-th for "min": the value only (100 - q)% of items go beyond.
    percentile: float | None = Field(default=None, gt=50, lt=100)
    #: False = reported in the table but not part of the verdict.
    assess: bool = True
    #: "pressure" (the result's pressure unit), "1" (dimensionless), or a literal unit.
    #: Inferred from the variable name when it contains "stress" or "strain".
    unit: str | None = None

    @model_validator(mode="after")
    def _unit_known(self) -> PrincipalMetric:
        if self.unit is None and "stress" not in self.variable and "strain" not in self.variable:
            raise ValueError(f"set `unit` for plot variable {self.variable!r} (it can't be inferred)")
        return self

    @property
    def name(self) -> str:
        tail = self.statistic if self.percentile is None else f"{self.statistic}_p{self.percentile:g}"
        return f"{tail}_principal_{self.principal}_{self.variable.replace(' ', '_')}"

    def reduce(self, values: np.ndarray) -> float:
        if self.percentile is None:
            return float(values.max() if self.statistic == "max" else values.min())
        q = self.percentile if self.statistic == "max" else 100.0 - self.percentile
        return float(np.percentile(values, q))

    def unit_for(self, units: UnitSystem) -> str:
        unit = self.unit or ("pressure" if "stress" in self.variable else "1")
        return units.pressure if unit == "pressure" else unit


_TAILS: tuple[tuple[Literal[1, 2, 3], Literal["max", "min"]], ...] = ((1, "max"), (3, "min"))
DEFAULT_METRICS = [
    PrincipalMetric(variable=variable, principal=principal, statistic=statistic, percentile=q, assess=q is not None)
    for variable in ("stress", "Lagrange strain")
    for principal, statistic in _TAILS
    for q in (None, 99.0, 95.0)
]


class HornExclusion(BioSimModel):
    """Leave out meniscus elements near the horn attachments."""

    #: Meniscus domains (structured hex meshes with horn-to-horn sweeps).
    regions: list[str] = Field(min_length=1)
    #: Fraction of the horn-to-horn arc length excluded at each end.
    fraction: float = Field(ge=0, lt=0.5)


class MeshConvergenceParams(BioSimModel):
    """The study's `mesh_convergence` config section."""

    #: Refinement levels, coarse -> fine (order matters): name -> overrides deep-merged
    #: into the config's `kneemesh.mesh`. `{}` is the production mesh itself.
    levels: dict[str, dict[str, JsonValue]] = Field(min_length=2)
    #: The level whose mesh the study uses; judged against the next finer level.
    production_level: str | None = None
    metrics: list[PrincipalMetric] = Field(default_factory=lambda: list(DEFAULT_METRICS), min_length=1)
    #: FEBio domains (kneemesh structure names) to assess; None = every domain the
    #: variable is plotted on.
    regions: list[str] | None = None
    #: Analysis times to compare at (must points); None = each run's final state.
    times: list[float] | None = None
    #: Measure only what happens after this analysis time, e.g. the start of the load
    #: step when earlier steps only initialize the model (distraction, positioning):
    #: each element's tensor at this time is subtracted before principal values are
    #: taken. None = absolute values.
    baseline_time: float | None = None
    time_tolerance: float = 1e-6
    #: Max relative change to the next finer level.
    tolerance: float = Field(default=0.05, gt=0)
    #: |q_finer| at or below this is treated as zero: the change is not assessed.
    abs_floor: float = Field(default=1e-12, ge=0)
    horn_exclusion: HornExclusion | None = None

    @model_validator(mode="after")
    def _production_is_a_level(self) -> MeshConvergenceParams:
        if self.production_level is not None and self.production_level not in self.levels:
            raise ValueError(f"production_level {self.production_level!r} is not one of the levels {list(self.levels)}")
        if self.baseline_time is not None and self.times is not None and min(self.times) <= self.baseline_time:
            raise ValueError(f"times {self.times} must all be after baseline_time {self.baseline_time}")
        return self


def principal_values(tensors: np.ndarray) -> np.ndarray:
    """(n, 6) symmetric tensors in FEBio order xx, yy, zz, xy, yz, xz ->
    (n, 3) principal values, largest first."""
    t = np.asarray(tensors, dtype=float)
    if t.ndim != 2 or t.shape[1] != 6:
        raise ValueError(f"expected symmetric tensors of shape (n, 6), got {t.shape}")
    xx, yy, zz, xy, yz, xz = t.T
    m = np.stack([np.stack([xx, xy, xz], -1), np.stack([xy, yy, yz], -1), np.stack([xz, yz, zz], -1)], -2)
    return np.linalg.eigvalsh(m)[:, ::-1]


def _select_states(states: h5py.Group, times: list[float] | None, tol: float) -> list[tuple[str, str, float]]:
    """-> [(time_point label, state key, actual time)]"""
    keys = sorted((str(k) for k in states), key=int)
    if not keys:
        raise ValueError("the result has no states")
    actual = {k: float(np.ravel(states[k].attrs.get("time", [np.nan]))[0]) for k in keys}
    if times is None:
        return [("final", keys[-1], actual[keys[-1]])]
    picked = []
    for t in times:
        k = min(keys, key=lambda k: abs(actual[k] - t))
        if abs(actual[k] - t) > tol:
            raise ValueError(f"no state at time {t} (nearest {actual[k]}); use must points, or set time_tolerance")
        picked.append((f"{t:g}", k, actual[k]))
    return picked


def _included(h5: h5py.File, p: MeshConvergenceParams) -> dict[str, np.ndarray]:
    """Element masks (True = use) of the horn-exclusion regions, from the result's mesh."""
    if p.horn_exclusion is None:
        return {}
    mesh = h5.get("meshes/0")
    if not isinstance(mesh, h5py.Group):
        raise TypeError("horn_exclusion needs the result's mesh (meshes/0)")
    nodes = np.asarray(mesh["nodes"])
    points = np.column_stack([nodes["x"], nodes["y"], nodes["z"]]).astype(float)
    masks = {}
    for region in p.horn_exclusion.regions:
        domain = mesh.get(f"domains/{region}")
        if not isinstance(domain, h5py.Dataset):
            raise KeyError(f"horn_exclusion: no domain {region!r} in the result")
        if domain.shape[1] - 1 not in (8, 20, 27):  # columns: element id + nodes
            raise ValueError(f"horn_exclusion: {region!r} is not a hex mesh ({domain.shape[1] - 1} nodes per element)")
        corners = np.asarray(domain[:, 1:9], dtype=np.int64)  # [element id, 0-based node indices...]
        masks[region] = ~near_horns(points, corners, p.horn_exclusion.fraction)
    return masks


def principal_extremes(h5: h5py.File, p: MeshConvergenceParams) -> list[dict[str, Any]]:
    """One row per (time point, metric, region) of one result file."""
    states = h5.get("states")
    if not isinstance(states, h5py.Group):
        raise TypeError("the result has no `states` group (not a pyfebio HDF5 result?)")
    included = _included(h5, p)
    base_key = None
    if p.baseline_time is not None:
        [(_, base_key, _)] = _select_states(states, [p.baseline_time], p.time_tolerance)

    def tensors(key: str, variable: str, region: str) -> np.ndarray:
        group = states.get(f"{key}/element_data/{variable}")
        if not isinstance(group, h5py.Group):
            raise KeyError(f"plot variable {variable!r} is not in the result at state {key}: add it to febio.model.plot_variables")
        ds = group.get(region)
        if not isinstance(ds, h5py.Dataset):
            raise KeyError(f"{variable!r} has no data for domain {region!r} at state {key} (has {sorted(group)})")
        return np.asarray(ds)

    rows = []
    for time_point, key, time in _select_states(states, p.times, p.time_tolerance):
        if key == base_key:
            raise ValueError(f"time point {time_point} is the baseline state itself")
        for metric in p.metrics:
            group = states.get(f"{key}/element_data/{metric.variable}")
            if not isinstance(group, h5py.Group):
                raise KeyError(f"plot variable {metric.variable!r} is not in the result: add it to febio.model.plot_variables")
            for region in p.regions or sorted(group):
                t = tensors(key, metric.variable, region)
                if base_key is not None:
                    t = t - tensors(base_key, metric.variable, region)
                values = principal_values(t)[:, metric.principal - 1]
                n_elements = len(values)
                if region in included:
                    if len(included[region]) != n_elements:
                        raise ValueError(f"{region}: {n_elements} {metric.variable!r} values for {len(included[region])} elements")
                    values = values[included[region]]
                rows.append(
                    {
                        "time_point": time_point,
                        "state": int(key),
                        "time": time,
                        "baseline_time": p.baseline_time,
                        "metric": metric.name,
                        "variable": metric.variable,
                        "principal": metric.principal,
                        "statistic": metric.statistic,
                        "percentile": metric.percentile,
                        "assessed": metric.assess,
                        "region": region,
                        "n_elements": n_elements,
                        "n_items": len(values),
                        "value": metric.reduce(values),
                    }
                )
    return rows


def _relative_changes(df: pl.DataFrame, abs_floor: float) -> pl.DataFrame:
    key = ["metric", "region", "time_point"]
    df = df.sort([*key, "level_index"])

    def rel(ref: pl.Expr) -> pl.Expr:
        return pl.when(ref.abs() > abs_floor).then((ref - pl.col("value")).abs() / ref.abs())

    return df.with_columns(
        rel(pl.col("value").shift(-1).over(key)).alias("rel_change_to_finer"),
        rel(pl.col("value").last().over(key)).alias("rel_diff_to_finest"),
    )


def _summary(df: pl.DataFrame, levels: list[dict[str, Any]], p: MeshConvergenceParams) -> dict[str, Any]:
    for info in levels:
        rows = df.filter(pl.col("level") == info["level"], pl.col("assessed"), pl.col("rel_change_to_finer").is_not_null())
        if rows.is_empty():
            info.update(within_tolerance=None, max_rel_change_to_finer=None, worst=None)
            continue
        worst = rows.sort("rel_change_to_finer").row(-1, named=True)
        info.update(
            within_tolerance=bool(worst["rel_change_to_finer"] <= p.tolerance),
            max_rel_change_to_finer=worst["rel_change_to_finer"],
            worst={k: worst[k] for k in ("metric", "region", "time_point", "value", "unit")},
        )
    n = [info["n_elements"] for info in levels]
    summary: dict[str, Any] = {
        "tolerance": p.tolerance,
        "levels": levels,
        "monotonic_refinement": all(a < b for a, b in pairwise(n)),
        "production_level": p.production_level,
    }
    if p.production_level is None:
        verdict, reason = "not_assessed", "no production_level configured"
    elif failed := [i["level"] for i in levels if not i["solver_converged"]]:
        verdict, reason = "not_assessed", f"FEBio did not terminate normally for levels {failed}"
    elif not summary["monotonic_refinement"]:
        verdict, reason = "not_assessed", f"element counts do not increase from level to level: {n}"
    else:
        info = next(i for i in levels if i["level"] == p.production_level)
        if info["within_tolerance"] is None:
            verdict, reason = "not_assessed", "the production level needs a finer level to compare with"
        elif info["within_tolerance"]:
            verdict, reason = "converged", f"every assessed QoI changes <= {p.tolerance:g} at the next finer level"
        else:
            verdict, reason = "not_converged", f"max relative change {info['max_rel_change_to_finer']:.3g} > {p.tolerance:g}"
    summary.update(verdict=verdict, reason=reason)
    return summary


def mesh_convergence(
    ctx: WorkflowContext,
    subject: str,
    mesh_handles: Sequence[Path],
    hdf5_handles: Sequence[Path],
    params: dict[str, Any],
    out: Path,
) -> None:
    """Compare one subject's QoIs across mesh refinement levels. Handles are given per
    level, in the order of `params["levels"]` (coarse -> fine). Produces a long table
    (one row per level, QoI, region and time point) and a summary with the verdict
    (also stored in the summary artifact's metadata, so it is queryable)."""
    p = MeshConvergenceParams.model_validate(params)
    if not len(mesh_handles) == len(hdf5_handles) == len(p.levels):
        raise ValueError(f"need one mesh and one result handle per level {list(p.levels)}")
    tracker = ctx.tracker()
    with tracker.activity(
        "mesh_convergence",
        "verification",
        subject_id=ctx.subject_id(subject),
        parameters=p.model_dump(mode="json"),
        code_ref=f"{__name__}:mesh_convergence",
    ) as act:
        frames, levels = [], []
        for i, (level, mesh_h, result_h) in enumerate(zip(p.levels, read_handles(mesh_handles), read_handles(hdf5_handles), strict=True)):
            for structure, art in mesh_h.artifacts.items():
                act.use(art, role=f"mesh:{level}:{structure}", materialize=False)
            result = result_h.one("hdf5")
            meta = result.metadata
            if not isinstance(meta, SimulationResultMeta):
                raise TypeError(f"level {level}: expected a simulation_result artifact, got kind={meta.kind!r}")
            with h5py.File(act.use(result, role=f"result:{level}")) as f:
                rows = principal_extremes(f, p)
            units = {m.name: m.unit_for(meta.units) for m in p.metrics}
            for r in rows:
                r.update(level=level, level_index=i, unit=units[r["metric"]], solver_converged=meta.converged)
            frames.append(pl.DataFrame(rows, infer_schema_length=None))
            n_elements = {r["region"]: r["n_elements"] for r in rows}
            levels.append(
                {
                    "level": level,
                    "level_index": i,
                    "solver_converged": meta.converged,
                    # elements in the compared domains (`regions`), not the whole model
                    "n_elements": sum(n_elements.values()),
                }
            )
        df = _relative_changes(pl.concat(frames, how="vertical_relaxed"), p.abs_floor)
        df = df.with_columns(
            (pl.col("rel_change_to_finer") <= p.tolerance).alias("within_tolerance"),
            pl.lit(subject).alias("subject"),
        ).sort(["level_index", "metric", "region", "time_point"])
        summary = _summary(df, levels, p)

        pq = act.workdir / "mesh_convergence.parquet"
        df.write_parquet(pq)
        table = act.produce(
            pq,
            name="mesh_convergence",
            format=FileFormat.PARQUET,
            metadata=TableMeta(n_rows=df.height, columns={k: str(v) for k, v in df.schema.items()}),
        )
        js = act.workdir / "mesh_convergence_summary.json"
        js.write_text(json.dumps(summary, indent=2))
        summary_art = act.produce(
            js,
            name="mesh_convergence_summary",
            format=FileFormat.JSON,
            metadata=GenericMeta(description="mesh convergence summary", extra=summary),
        )
    print(f"mesh convergence {subject}: {summary['verdict']} ({summary['reason']})")
    ArtifactHandle(activity_id=act.id, artifacts={"table": table, "summary": summary_art}).write(out)
