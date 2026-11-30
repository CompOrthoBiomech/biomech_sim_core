"""V&V40 calculation verification: mesh convergence (ADR-0007, ADR-0012).

One subject is meshed at several refinement levels (coarse -> fine), each level is
built, solved and converted exactly like the production model, and
`mesh_convergence` compares the levels' quantities of interest. It is a
`verification` activity whose inputs are every level's meshes and results, so a
`CredibilityEvidence` record can point straight at it.

QoIs (`FieldMetric`) are tail statistics, over the items of a domain (elements,
`element_data`) or a surface (facets, `surface_data`), of one measure of an FEBio plot
variable: a principal value of a symmetric tensor, its effective (von Mises
equivalent) value, or a scalar's value. Each metric can name its own `regions`, so
e.g. isotropic tissues can be judged by effective and 3rd principal values,
fibre-reinforced ones by 1st and 3rd principal values, and contact surfaces by contact
pressure (`nonzero_only`: over the contact patch, not the whole surface; `sum_copies`:
the total over every interface acting on a surface). The defaults
are, for Cauchy stress and Green-Lagrange strain on every domain:

  * the 1st (largest) principal value's upper tail - tension
  * the 3rd (smallest) principal value's lower tail - compression

each as the 99th and 95th percentile ("max_p99" = exceeded by 1% of the domain's
elements; "min_p1" = the 1st percentile, configured as percentile 99 of the lower tail), plus the single-element peak (max / min).
Peaks are reported but not assessed by default: at contact edges, rigid attachments
and other stress concentrations they grow with refinement and need not converge even
when the model does. Percentiles are over items, not volume- or area-weighted, so they
assume roughly uniform element sizes within a domain.

Meniscal horns: `horn_exclusion` leaves out each listed meniscus's elements within
`fraction` of the horn-to-horn arc length of either horn end, measured along each
element's own circumferential chord of the structured hex mesh
(`biomech_sim_core.knee.meniscus`). The horn attachments (rigid ties to fixed points)
and the posterior horn's kink concentrate stress there; those values depend on the
attachment idealisation, not on the discretization of the rest of the meniscus. The
excluded domains' surfaces (named `<domain>_<face set>`) lose the facets of the excluded
elements as well.

Initialization steps: when earlier steps only set the model up (distraction,
displacement-controlled positioning that resolves segmentation overclosure), their
stresses depend on how the overlapping surfaces are faceted and need not converge,
while the response to the actual load does. `baseline_time` (e.g. the load step's
start) subtracts each item's value (tensor or scalar) at that time before the measure is
taken, so the QoIs measure only the load step. The increments are tensor
differences: for Green-Lagrange strain both lie in the reference frame; for Cauchy
stress both are spatial, which is fine while the rotations between the two times
stay small (a load step on an already-seated joint).

`n_elements` is the size of the domain (elements) or surface (facets) in the result
file; `n_items` is how many of them a QoI was computed over (after horn exclusion and
`nonzero_only`). A QoI with no items (e.g. no contact) is null and not assessed. A
level's size (`n_elements` in the summary) counts the elements of the compared
domains only.

Tensor measures are in `biomech_sim_core.fields` (FEBio's component order is
xx, yy, zz, xy, yz, xz).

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

from ..fields import effective_values, principal_values, tensor_kind
from ..knee.meniscus import near_horns
from ..models import FileFormat, GenericMeta, SimulationResultMeta, TableMeta, UnitSystem
from ..models.common import BioSimModel
from ..workflow import ArtifactHandle, WorkflowContext, read_handles

Measure = Literal["principal_1", "principal_2", "principal_3", "effective", "value"]


class FieldMetric(BioSimModel):
    """A tail statistic, over the items (elements or facets) of a domain or surface, of
    one measure of a plot variable: a principal value or the effective (von Mises)
    value of a symmetric tensor, or a scalar's value."""

    variable: str  # FEBio plot variable, e.g. "stress" (Cauchy), "Lagrange strain" (Green-Lagrange), "contact pressure"
    #: principal_1 = largest, principal_3 = smallest; effective = von Mises equivalent
    #: (sqrt(3/2 s:s) of the deviator s for stress, sqrt(2/3 e:e) for strain); value = a
    #: scalar variable.
    measure: Measure
    statistic: Literal["max", "min"]  # which tail
    #: None = the single-item extreme. q in (50, 100) = the q-th percentile for "max",
    #: the (100 - q)-th for "min": the value only (100 - q)% of items go beyond.
    percentile: float | None = Field(default=None, gt=50, lt=100)
    #: False = reported in the table but not part of the verdict.
    assess: bool = True
    #: "element" (element_data, per domain) or "surface" (surface_data, per surface,
    #: e.g. contact pressure).
    location: Literal["element", "surface"] = "element"
    #: Domains or surfaces; None = the study's `regions` (element metrics) or every
    #: surface the variable is plotted on (surface metrics).
    regions: list[str] | None = None
    #: Only items whose value is nonzero at the compared time (before any baseline is
    #: subtracted), e.g. contact pressure over the contact patch: over the whole
    #: surface most facets are out of contact, so the tails would mostly measure the
    #: patch's size.
    nonzero_only: bool = False
    #: Leave out items with |value| < threshold (the measured value, after the
    #: baseline is subtracted; in the metric's unit) before taking the statistic.
    #: Unloaded regions are mostly near zero, so percentiles over a whole domain
    #: measure the loaded region's size and edge rather than its tissue: in
    #: knee_contact, 70-86% of femoral cartilage elements are within 5% of zero and its
    #: p5 3rd principal stress was -2.0 MPa over all elements, -5.9 MPa over the loaded
    #: ones. Absolute, not relative to the peak: peaks don't converge, so a relative
    #: cut-off would move the region between levels for numerical reasons.
    threshold: float | None = Field(default=None, ge=0)
    #: Surface metrics: each region is a surface (e.g. a kneemesh face set) whose
    #: per-interface copies, <region>@<other surface>, are plotted separately; their
    #: values are summed facet by facet first (the copies have the same facets). For
    #: contact pressure this is the total pressure on the surface, as FEBio Studio
    #: shows it on the original surface. None regions = every such surface plotted.
    sum_copies: bool = False
    #: "pressure" (the result's pressure unit), "1" (dimensionless), or a literal unit.
    #: Inferred when the variable name contains "stress", "pressure" or "strain".
    unit: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> FieldMetric:
        if self.sum_copies and self.location != "surface":
            raise ValueError("sum_copies is for surface metrics (location: surface)")
        if self.unit is None and self._kind is None:
            raise ValueError(f"set `unit` for plot variable {self.variable!r} (it can't be inferred)")
        if self.measure == "effective":
            if self.statistic != "max":
                raise ValueError("an effective value is >= 0: only its upper tail (statistic: max) is meaningful")
            if self._kind not in ("stress", "strain"):
                raise ValueError(f"effective value of {self.variable!r}: needs a stress or strain variable")
        return self

    @property
    def _kind(self) -> Literal["stress", "strain"] | None:
        return tensor_kind(self.variable)

    @property
    def tail_percentile(self) -> float | None:
        """The percentile actually taken: `percentile` for the upper tail (max), its
        complement for the lower tail (min), e.g. 5 for min with percentile 95."""
        if self.percentile is None:
            return None
        return self.percentile if self.statistic == "max" else 100.0 - self.percentile

    @property
    def name(self) -> str:
        """e.g. max_p99_principal_1_stress, min_p5_principal_3_stress: the percentile in
        the name is the one taken (the 5th for a compressive tail), not `percentile`."""
        tail = self.statistic if self.percentile is None else f"{self.statistic}_p{self.tail_percentile:g}"
        measure = "" if self.measure == "value" else f"_{self.measure}"
        return f"{tail}{measure}_{self.variable.replace(' ', '_')}"

    def measure_of(self, data: np.ndarray) -> np.ndarray:
        """(n, 6) symmetric tensors (FEBio order) or (n,) / (n, 1) scalars -> (n,)"""
        if self.measure == "value":
            values = np.asarray(data, dtype=float)
            if values.ndim == 2 and values.shape[1] == 1:
                values = values[:, 0]
            if values.ndim != 1:
                raise ValueError(f"{self.variable!r} is not a scalar (shape {values.shape}): use a tensor measure")
            return values
        if self.measure == "effective":
            return effective_values(data, "stress" if self._kind == "stress" else "strain")
        return principal_values(data)[:, int(self.measure[-1]) - 1]

    def reduce(self, values: np.ndarray) -> float | None:
        if len(values) == 0:
            return None
        q = self.tail_percentile
        if q is None:
            return float(values.max() if self.statistic == "max" else values.min())
        return float(np.percentile(values, q))

    def unit_for(self, units: UnitSystem) -> str:
        unit = self.unit or ("pressure" if self._kind == "stress" else "1")
        return units.pressure if unit == "pressure" else unit


_TAILS: tuple[tuple[Measure, Literal["max", "min"]], ...] = (("principal_1", "max"), ("principal_3", "min"))
DEFAULT_METRICS = [
    FieldMetric(variable=variable, measure=measure, statistic=statistic, percentile=q, assess=q is not None)
    for variable in ("stress", "Lagrange strain")
    for measure, statistic in _TAILS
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
    metrics: list[FieldMetric] = Field(default_factory=lambda: list(DEFAULT_METRICS), min_length=1)
    #: FEBio domains (kneemesh structure names) of element metrics without their own
    #: `regions`; None = every domain the variable is plotted on.
    regions: list[str] | None = None
    #: Analysis times to compare at (must points); None = each run's final state.
    times: list[float] | None = None
    #: Measure only what happens after this analysis time, e.g. the start of the load
    #: step when earlier steps only initialize the model (distraction, positioning):
    #: each item's value at this time is subtracted before the measure is taken.
    #: None = absolute values.
    baseline_time: float | None = None
    time_tolerance: float = 1e-6
    #: Max relative change to the next finer level.
    tolerance: float = Field(default=0.05, gt=0)
    #: |q_finer| at or below this is treated as zero: the change is not assessed.
    abs_floor: float = Field(default=1e-12, ge=0)
    #: Plot variable -> near-zero threshold in its unit, for metrics without their own
    #: `threshold` (see FieldMetric.threshold), e.g. {stress: 0.05, Lagrange strain: 0.001}.
    thresholds: dict[str, float] = Field(default_factory=dict)
    horn_exclusion: HornExclusion | None = None

    @model_validator(mode="after")
    def _production_is_a_level(self) -> MeshConvergenceParams:
        if self.production_level is not None and self.production_level not in self.levels:
            raise ValueError(f"production_level {self.production_level!r} is not one of the levels {list(self.levels)}")
        if self.baseline_time is not None and self.times is not None and min(self.times) <= self.baseline_time:
            raise ValueError(f"times {self.times} must all be after baseline_time {self.baseline_time}")
        return self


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


def _included(h5: h5py.File, p: MeshConvergenceParams) -> tuple[dict[str, np.ndarray], dict[str, set[int]]]:
    """Horn exclusion, from the result's mesh: element masks (True = use) of the
    horn-exclusion domains, and the nodes of their included elements (a surface facet
    of such a domain is used when all its nodes are)."""
    if p.horn_exclusion is None:
        return {}, {}
    mesh = h5.get("meshes/0")
    if not isinstance(mesh, h5py.Group):
        raise TypeError("horn_exclusion needs the result's mesh (meshes/0)")
    nodes = np.asarray(mesh["nodes"])
    points = np.column_stack([nodes["x"], nodes["y"], nodes["z"]]).astype(float)
    masks, kept_nodes = {}, {}
    for region in p.horn_exclusion.regions:
        domain = mesh.get(f"domains/{region}")
        if not isinstance(domain, h5py.Dataset):
            raise KeyError(f"horn_exclusion: no domain {region!r} in the result")
        if domain.shape[1] - 1 not in (8, 20, 27):  # columns: element id + nodes
            raise ValueError(f"horn_exclusion: {region!r} is not a hex mesh ({domain.shape[1] - 1} nodes per element)")
        connectivity = np.asarray(domain[:, 1:], dtype=np.int64)  # [element id, 0-based node indices...]
        masks[region] = ~near_horns(points, connectivity[:, :8], p.horn_exclusion.fraction)
        kept_nodes[region] = set(connectivity[masks[region]].ravel().tolist())
    return masks, kept_nodes


def _surface_mask(h5: h5py.File, surface: str, nodes: set[int]) -> np.ndarray:
    """Facets of `surface` (True = use) whose nodes are all in `nodes`."""
    facets = h5.get(f"meshes/0/surfaces/{surface}")
    if not isinstance(facets, h5py.Dataset):
        raise KeyError(f"horn_exclusion: no surface {surface!r} in the result's mesh")
    rows = np.asarray(facets, dtype=np.int64)  # [facet id, n nodes, 0-based node indices...]
    return np.array([all(int(n) in nodes for n in row[2 : 2 + row[1]]) for row in rows], dtype=bool)


def field_extremes(h5: h5py.File, p: MeshConvergenceParams) -> list[dict[str, Any]]:
    """One row per (time point, metric, region) of one result file."""
    states = h5.get("states")
    if not isinstance(states, h5py.Group):
        raise TypeError("the result has no `states` group (not a pyfebio HDF5 result?)")
    element_masks, kept_nodes = _included(h5, p)
    surface_masks: dict[str, np.ndarray] = {}

    def mask(metric: FieldMetric, region: str, facets_of: str) -> np.ndarray | None:
        if metric.location == "element":
            return element_masks.get(region)
        owner = next((d for d in kept_nodes if region.startswith(f"{d}_")), None)  # surfaces are <structure>_<face set>
        if owner is None:
            return None
        if facets_of not in surface_masks:
            surface_masks[facets_of] = _surface_mask(h5, facets_of, kept_nodes[owner])
        return surface_masks[facets_of]

    base_key = None
    if p.baseline_time is not None:
        [(_, base_key, _)] = _select_states(states, [p.baseline_time], p.time_tolerance)

    def plotted(key: str, metric: FieldMetric) -> h5py.Group:
        group = states.get(f"{key}/{metric.location}_data/{metric.variable}")
        if not isinstance(group, h5py.Group):
            raise KeyError(
                f"{metric.location} plot variable {metric.variable!r} is not in the result at state {key}: add it to febio.model.plot_variables"
            )
        return group

    def sources(key: str, metric: FieldMetric, region: str) -> list[str]:
        """The plotted surfaces/domains whose data make up `region`."""
        if not metric.sum_copies:
            return [region]
        names = sorted(n for n in map(str, plotted(key, metric)) if n.startswith(f"{region}@"))
        if not names:
            raise KeyError(f"{metric.variable!r}: no per-interface copies {region}@... at state {key} (has {sorted(plotted(key, metric))})")
        surfaces = h5.get("meshes/0/surfaces")
        if isinstance(surfaces, h5py.Group) and all(n in surfaces for n in names):
            first = np.asarray(surfaces[names[0]])[:, 1:]  # [facet id, n nodes, nodes...]
            if any(not np.array_equal(np.asarray(surfaces[n])[:, 1:], first) for n in names[1:]):
                raise ValueError(f"sum_copies: the copies of {region!r} do not have the same facets: {names}")
        return names

    def data(key: str, metric: FieldMetric, names: list[str]) -> np.ndarray:
        group = plotted(key, metric)
        out = []
        for name in names:
            ds = group.get(name)
            if not isinstance(ds, h5py.Dataset):
                raise KeyError(f"{metric.variable!r} has no data for {metric.location} {name!r} at state {key} (has {sorted(group)})")
            out.append(np.asarray(ds, dtype=float))
        return np.sum(out, axis=0)

    def default_regions(key: str, metric: FieldMetric) -> list[str]:
        if metric.location == "element" and p.regions:
            return p.regions
        names = sorted(plotted(key, metric))
        return sorted({n.split("@")[0] for n in names if "@" in n}) if metric.sum_copies else names

    rows = []
    for time_point, key, time in _select_states(states, p.times, p.time_tolerance):
        if key == base_key:
            raise ValueError(f"time point {time_point} is the baseline state itself")
        for metric in p.metrics:
            for region in metric.regions or default_regions(key, metric):
                names = sources(key, metric, region)
                d = data(key, metric, names)
                use = np.ones(len(d), dtype=bool)
                if metric.nonzero_only:
                    use &= np.any(d.reshape(len(d), -1) != 0, axis=1)
                if base_key is not None:
                    d = d - data(base_key, metric, names)
                values = metric.measure_of(d)
                n_total = len(values)
                threshold = metric.threshold if metric.threshold is not None else p.thresholds.get(metric.variable)
                if threshold is not None:
                    use &= np.abs(values) >= threshold
                if (m := mask(metric, region, names[0])) is not None:
                    if len(m) != n_total:
                        raise ValueError(f"{region}: {n_total} {metric.variable!r} values for {len(m)} items in the mesh")
                    use &= m
                values = values[use]
                rows.append(
                    {
                        "time_point": time_point,
                        "state": int(key),
                        "time": time,
                        "baseline_time": p.baseline_time,
                        "metric": metric.name,
                        "variable": metric.variable,
                        "measure": metric.measure,
                        "location": metric.location,
                        "statistic": metric.statistic,
                        "percentile": metric.percentile,
                        "assessed": metric.assess,
                        "region": region,
                        "n_elements": n_total,
                        "n_items": len(values),
                        "threshold": threshold,
                        "sources": names,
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
                rows = field_extremes(f, p)
            units = {m.name: m.unit_for(meta.units) for m in p.metrics}
            for r in rows:
                r.update(level=level, level_index=i, unit=units[r["metric"]], solver_converged=meta.converged)
            frames.append(pl.DataFrame(rows, infer_schema_length=None))
            n_elements = {r["region"]: r["n_elements"] for r in rows if r["location"] == "element"}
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
