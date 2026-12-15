"""V&V40 calculation verification: mesh convergence (ADR-0007, ADR-0012).

One subject is meshed at several refinement levels (coarse -> fine), each level is
built, solved and converted exactly like the production model, and
`mesh_convergence` compares the levels' quantities of interest. It is a
`verification` activity whose inputs are every level's results (which lead back to its model and meshes), so a
`CredibilityEvidence` record can point straight at it.

QoIs (`FieldMetric`) are measures of an FEBio plot variable over the items of a domain
(elements, `element_data`) or a surface (facets, `surface_data`): a principal value of a
symmetric tensor, its effective (von Mises equivalent) value, or a scalar's value. Each
metric can name its own `regions`, so e.g. isotropic tissues can be judged by effective
and 3rd principal values, fibre-reinforced ones by 1st and 3rd principal values, and
contact surfaces by contact pressure (`nonzero_only`: over the contact patch, not the
whole surface; `sum_copies`: the total over every interface acting on a surface), or by
"traction pressure", the contact pressure recovered from the solid's stress
(-n . sigma . n, `FebioResult.traction_pressure`; one value per facet of the surface, so
no `sum_copies`). knee_contact judges contact by traction pressure: it hardly depends on
how the contact algorithm smooths its multipliers (sliding-elastic smooth_aug), which
the contact pressure does.

Two kinds of statistic:

  * "rms" (assessed by default): a pointwise comparison of the fields. Every level is
    interpolated to the items of the finest level with vtkProbeFilter
    (`biomech_sim_core.io.transfer`; element values averaged to the nodes and
    interpolated, or piecewise constant), and the change between two levels is the
    volume- (area-) weighted RMS of their difference over the items loaded in either,
    relative to the finer level's RMS there. It sees a hot spot that moves or changes
    shape, which the tail statistics of each level alone can miss.
  * "max" / "min" (reported by default): a tail statistic of each level on its own, the
    99th / 95th percentile ("max_p99" = exceeded by 1% of the domain's elements;
    "min_p1" = the 1st percentile, configured as percentile 99 of the lower tail) or
    the single-item peak. Peaks at contact edges, rigid attachments and other stress
    concentrations grow with refinement and need not converge even when the model
    does. Percentiles are over items, not volume- or area-weighted.

The defaults, for Cauchy stress and Green-Lagrange strain on every domain, are the RMS
change ("nodal stress", "nodal strain") of the 1st (tension) and 3rd (compression) principal values, plus each one's
99th / 95th percentile tails and peak, reported only.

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
`nonzero_only`; for rms metrics, items of the finest level compared with the next finer
level). rms rows also report `n_unmapped` (finest-level items outside this level's mesh
by more than `snap` x its element size, left out), `max_snap_distance` and the absolute
`rms_diff_to_finer` / `rms_diff_to_finest` (in the QoI's unit). A QoI with no items
(e.g. no contact) is null and not assessed. A level's size (`n_elements` in the summary)
counts the elements of the compared domains only.

Nodal variables (`fields.is_nodal`): FEBio writes "stress" and "Lagrange strain" as one
value per element, so comparing them point by point needs an average to the nodes, which
misses the values at free surfaces (ADR-0017). "nodal stress" and "nodal strain"
(Green-Lagrange) are extrapolated by FEBio from each element's integration points to its
nodes with the shape functions; they are averaged at the nodes within a domain and
interpolated with the shape functions. They are for rms metrics; tail statistics are over
elements. The SPR variables ("SPR stress", ...) work too, but fit a patch of elements
around each node: less certain where the tissue is thin, and wrong for tet4 domains
(FEBio 4.13), which are refused.

Replayed motion (`replay`): when a rigid body has free translations (it settles on the
contact surfaces), where it settles depends on the mesh, so the levels are loaded in
slightly different poses and a point-by-point comparison mixes that with the error of the
fields. With `replay`, the finest level settles freely, `rigid_motion` records its path,
and every coarser level is solved again with the path prescribed on those axes. The
fields are compared between the replayed levels and the finest. The free solves are
compared on their own: `settled_translation` (reported, not assessed) is each level's free
displacement along the replayed axes, and its change in the length unit is in
`rms_diff_to_finer`. `replay_force` is the force needed to keep a level on the path
(zero in the finest): small against the load when the poses are nearly equilibrium ones.

Gamma index (`gamma`; reported, and with `criterion: gamma` assessed): as in radiotherapy dose comparison, each
item may differ by `value` (a fraction of the finest level's `relative_to` percentile) or
be displaced by `distance`, combined in quadrature. With the field's gradient g, the
smallest combined distance has the closed form
gamma = |difference| / sqrt(value^2 + (distance g)^2) (Bakai et al. 2003), valid for a
distance well below the element size. `gamma_pass_to_finer` is the volume (area) fraction
of the compared items with gamma <= 1 and `value_pass_to_finer` the same with no distance
allowed, so their difference is what a small shift explains.

Difference maps (`DifferenceMaps`; `difference_maps: true`): to see *where* the levels
differ, rms comparisons are also written on the finest mesh as a multi-block VTKHDF
artifact, one block per domain or surface, undeformed (the finest level's `displacement`
is there to warp by). Cell arrays per QoI: `value_*` (each level's field as compared),
`diff_*` (finer minus coarser, signed, in the QoI's unit) and `rel_diff_*` (that
difference over the finer level's RMS). The volume- (area-) weighted RMS of a
`rel_diff_*` array is exactly the QoI's relative change (and `gamma_*`, see above), so cells well above the
`tolerance` are what drives it. Items left out of the comparison are NaN.

Tensor measures are in `biomech_sim_core.fields` (FEBio's component order is
xx, yy, zz, xy, yz, xz).

Criterion (`criterion`): for each assessed QoI, region and time point, from a level to the
next finer one::

  rms (default): the relative change must be <= `tolerance` (the study's, or the metric's
    own): for rms metrics the RMS of the difference relative to the finer level's RMS
    (above); for tail statistics |q_finer - q| / |q_finer|;
  gamma: an rms metric's gamma pass rate must be >= `gamma.pass_rate` (e.g. 95% of the
    compared volume within `gamma.value` or a `gamma.distance` shift); its RMS change is
    only reported. It tolerates a field that is slightly displaced between meshes, which
    a pointwise RMS counts as error. A body that settles freely (`free_bodies`, or
    `replay`) must move <= `gamma.distance` from its finer level's settled position, so
    free solves can be compared directly without `replay`. Tail statistics keep their
    relative change.

Each row's `criterion` and `margin` (<= 1 passes) are in the table, and the summary
reports each level's lowest gamma pass rate. A level passes when all its assessed QoIs do. The
production level (the mesh the study actually uses) is "converged" when it passes and every level's FEBio run terminated normally. The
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

from ..fields import difference_array, effective_values, is_derived, is_nodal, is_spr, principal_values, tensor_kind
from ..io.febio_result import FebioResult
from ..knee.meniscus import near_horns
from ..models import CoordinateFrame, FileFormat, GenericMeta, MeshMeta, SimulationResultMeta, TableMeta, UnitSystem
from ..models.common import BioSimModel
from ..workflow import ArtifactHandle, WorkflowContext, read_handles

Measure = Literal["principal_1", "principal_2", "principal_3", "effective", "value"]


class FieldMetric(BioSimModel):
    """A tail statistic, over the items (elements or facets) of a domain or surface, of
    one measure of a plot variable: a principal value or the effective (von Mises)
    value of a symmetric tensor, or a scalar's value."""

    #: FEBio plot variable, e.g. "stress" (Cauchy), "Lagrange strain" (Green-Lagrange),
    #: "contact pressure", or the derived "traction pressure" (surface; needs "stress"
    #: and "contact pressure" plotted).
    variable: str
    #: principal_1 = largest, principal_3 = smallest; effective = von Mises equivalent
    #: (sqrt(3/2 s:s) of the deviator s for stress, sqrt(2/3 e:e) for strain); value = a
    #: scalar variable.
    measure: Measure
    #: "max" / "min": a tail statistic of each level on its own. "rms": a pointwise
    #: comparison - every level's field is interpolated to the reference (finest)
    #: level's items (`biomech_sim_core.io.transfer`) and the volume- (area-) weighted
    #: RMS difference to the next finer level, relative to that level's RMS, is the
    #: change. It sees a hot spot that moves or changes shape, which a tail statistic
    #: of each level alone can miss.
    statistic: Literal["max", "min", "rms"]
    #: None = the single-item extreme. q in (50, 100) = the q-th percentile for "max",
    #: the (100 - q)-th for "min": the value only (100 - q)% of items go beyond.
    percentile: float | None = Field(default=None, gt=50, lt=100)
    #: False = reported in the table but not part of the verdict.
    assess: bool = True
    #: Max relative change to the next finer level for this metric; None = the study's
    #: `tolerance`. Say in the config why a metric has its own.
    tolerance: float | None = Field(default=None, gt=0)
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
    #: rms only: also leave out items whose |value| is below this fraction of the
    #: reference (finest) level's `relative_to` percentile of |value| over the region
    #: (its items above `threshold`). Low-value items have large relative changes that
    #: matter little: e.g. 0.1 compares only where the field is >= 10% of its p99. One
    #: cut-off per region and time, from the reference level, for every level. A
    #: percentile rather than the max, because peaks at stress concentrations do not
    #: converge and would move the cut-off. None = the study's `relative_threshold`.
    relative_threshold: float | None = Field(default=None, ge=0, lt=1)
    #: Surface metrics: each region is a surface (e.g. a kneemesh face set) whose
    #: per-interface copies, <region>@<other surface>, are plotted separately; their
    #: values are summed facet by facet first (the copies have the same facets). For
    #: contact pressure this is the total pressure on the surface, as FEBio Studio
    #: shows it on the original surface. None regions = every such surface plotted.
    sum_copies: bool = False
    #: rms only: "point" = the coarser field averaged to its nodes and interpolated
    #: with the shape functions (as FEBio Studio shows it), "cell" = the value of the
    #: coarser element containing the target (piecewise constant).
    interpolation: Literal["point", "cell"] = "point"
    #: "pressure" (the result's pressure unit), "1" (dimensionless), or a literal unit.
    #: Inferred when the variable name contains "stress", "pressure" or "strain".
    unit: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> FieldMetric:
        if self.sum_copies and self.location != "surface":
            raise ValueError("sum_copies is for surface metrics (location: surface)")
        if is_derived(self.variable) and (self.location != "surface" or self.sum_copies or self.measure != "value"):
            raise ValueError(f"{self.variable!r} is one value per facet of a surface: location: surface, measure: value, no sum_copies")
        if is_nodal(self.variable) and (self.statistic != "rms" or self.location != "element" or self.interpolation != "point"):
            raise ValueError(f"{self.variable!r} has nodal values: only for rms metrics on elements with interpolation: point")
        if self.unit is None and self._kind is None:
            raise ValueError(f"set `unit` for plot variable {self.variable!r} (it can't be inferred)")
        if self.statistic != "rms" and self.relative_threshold is not None:
            raise ValueError("relative_threshold is for rms metrics (tail statistics use the absolute threshold)")
        if self.statistic == "rms" and self.percentile is not None:
            raise ValueError("percentile is for tail statistics (max, min), not rms")
        if self.measure == "effective":
            if self.statistic == "min":
                raise ValueError("an effective value is >= 0: only its upper tail (statistic: max) or rms is meaningful")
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
        if self.statistic == "rms":
            tail = "rms" if self.interpolation == "point" else "rms_cell"
        else:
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
#: Assessed: the pointwise RMS change of the 1st and 3rd principal values. Reported
#: only: each level's peak and 99th / 95th percentile tails.
DEFAULT_METRICS = [
    *(FieldMetric(variable=variable, measure=measure, statistic="rms") for variable in ("nodal stress", "nodal strain") for measure, _ in _TAILS),
    *(
        FieldMetric(variable=variable, measure=measure, statistic=statistic, percentile=q, assess=False)
        for variable in ("stress", "Lagrange strain")
        for measure, statistic in _TAILS
        for q in (None, 99.0, 95.0)
    ),
]


class HornExclusion(BioSimModel):
    """Leave out meniscus elements near the horn attachments."""

    #: Meniscus domains (structured hex meshes with horn-to-horn sweeps).
    regions: list[str] = Field(min_length=1)
    #: Fraction of the horn-to-horn arc length excluded at each end.
    fraction: float = Field(ge=0, lt=0.5)


class GammaCriterion(BioSimModel):
    """Tolerances of the gamma index (see the module docstring)."""

    #: Allowed displacement of the field, in the mesh's length unit. From the expected
    #: shift between levels, not the element size: a larger one hides mesh error.
    distance: float = Field(ge=0)
    #: Allowed difference, as a fraction of the finest level's `relative_to` percentile of
    #: |value| over the region.
    value: float = Field(default=0.05, gt=0)
    #: The volume (area) fraction of the compared items that must have gamma <= 1
    #: (radiotherapy's usual 95%), with `criterion: gamma`.
    pass_rate: float = Field(default=0.95, gt=0, le=1)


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
    #: Max relative change to the next finer level, for metrics without their own `tolerance`.
    tolerance: float = Field(default=0.05, gt=0)
    #: |q_finer| at or below this is treated as zero: the change is not assessed.
    abs_floor: float = Field(default=1e-12, ge=0)
    #: Plot variable -> near-zero threshold in its unit, for metrics without their own
    #: `threshold` (see FieldMetric.threshold), e.g. {stress: 0.05, Lagrange strain: 0.001}.
    thresholds: dict[str, float] = Field(default_factory=dict)
    #: rms metrics without their own `relative_threshold` (see FieldMetric); None = off.
    relative_threshold: float | None = Field(default=None, ge=0, lt=1)
    #: The reference value of relative thresholds: this percentile of |value| on the
    #: reference level (100 = the max, sensitive to stress concentrations).
    relative_to: float = Field(default=99.0, gt=50, le=100)
    horn_exclusion: HornExclusion | None = None
    #: rms metrics: an item of the reference level outside a coarser level's mesh (a
    #: cell centre beyond its faceted boundary, a facet centre off its surface) takes
    #: the value at the closest point of that mesh when it is within `snap` x the
    #: coarser level's element size; further away, it is unmapped and left out.
    snap: float = Field(default=0.5, ge=0)
    #: Rigid body -> its free global axes, e.g. {femur: [x, y]}: the finest level's motion
    #: along them is prescribed on the coarser levels. Use it whenever a body's rest
    #: position is an outcome of the solution. Rotations must be held. {} = off.
    replay: dict[str, list[Literal["x", "y", "z"]]] = Field(default_factory=dict)
    #: Report the gamma index of the rms metrics; None = off.
    gamma: GammaCriterion | None = None
    #: What judges an assessed rms metric: "rms", its RMS change <= its tolerance; "gamma",
    #: its gamma pass rate >= `gamma.pass_rate` (and the RMS change is only reported).
    #: With "gamma", `free_bodies`' settled translations must change <= `gamma.distance`.
    criterion: Literal["rms", "gamma"] = "rms"
    #: Rigid body -> global axes along which it settles freely (an outcome of the
    #: solution), e.g. {femur: [x, y]}, without `replay`: each level's settled
    #: translation is reported from its own solve. Rotations must be held.
    free_bodies: dict[str, list[Literal["x", "y", "z"]]] = Field(default_factory=dict)
    #: Also write the rms metrics' fields and level-to-level differences on the finest
    #: mesh (`DifferenceMaps`), to see where the levels differ.
    difference_maps: bool = True

    @model_validator(mode="after")
    def _production_is_a_level(self) -> MeshConvergenceParams:
        if self.production_level is not None and self.production_level not in self.levels:
            raise ValueError(f"production_level {self.production_level!r} is not one of the levels {list(self.levels)}")
        if self.baseline_time is not None and self.times is not None and min(self.times) <= self.baseline_time:
            raise ValueError(f"times {self.times} must all be after baseline_time {self.baseline_time}")
        if self.criterion == "gamma" and self.gamma is None:
            raise ValueError("criterion: gamma needs the gamma settings (distance, value, pass_rate)")
        if self.replay and self.free_bodies:
            raise ValueError("free_bodies is for comparing free solves; with replay, its bodies settle freely already")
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
    """Facets of `surface` (True = use) whose nodes are all in `nodes`. A surface with
    per-interface copies only (<surface>@<other>) has their facets."""
    surfaces = h5.get("meshes/0/surfaces")
    facets = surfaces.get(surface) if isinstance(surfaces, h5py.Group) else None
    if facets is None and isinstance(surfaces, h5py.Group):
        facets = next((surfaces[k] for k in sorted(surfaces) if str(k).startswith(f"{surface}@")), None)
    if not isinstance(facets, h5py.Dataset):
        raise KeyError(f"horn_exclusion: no surface {surface!r} in the result's mesh")
    rows = np.asarray(facets, dtype=np.int64)  # [facet id, n nodes, 0-based node indices...]
    return np.array([all(int(n) in nodes for n in row[2 : 2 + row[1]]) for row in rows], dtype=bool)


def field_extremes(source: h5py.File | FebioResult, p: MeshConvergenceParams) -> list[dict[str, Any]]:
    """One row per (time point, metric, region) of one result file. Derived variables
    (traction pressure) need it as a `FebioResult`."""
    result = source if isinstance(source, FebioResult) else None
    h5 = source.h5 if isinstance(source, FebioResult) else source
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

    order = sorted(states, key=int)

    def derived(key: str, metric: FieldMetric, name: str) -> np.ndarray | None:
        if result is None:
            raise TypeError(f"{metric.variable!r} is computed from the result: pass field_extremes a FebioResult")
        return result.raw(order.index(key), "surface", metric.variable, name)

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
        if is_derived(metric.variable):
            if (values := derived(key, metric, names[0])) is None:
                raise KeyError(
                    f"{metric.variable!r} can't be computed on {names[0]!r} at state {key}: needs a solid under it, and stress and contact pressure plotted"
                )
            return values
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
        if is_derived(metric.variable):
            if result is None:
                raise TypeError(f"{metric.variable!r} is computed from the result: pass field_extremes a FebioResult")
            return sorted(result.surface_data(order.index(key), metric.variable, "value"))
        names = sorted(plotted(key, metric))
        return sorted({n.split("@")[0] for n in names if "@" in n}) if metric.sum_copies else names

    rows = []
    for time_point, key, time in _select_states(states, p.times, p.time_tolerance):
        if key == base_key:
            raise ValueError(f"time point {time_point} is the baseline state itself")
        for metric in p.metrics:
            if metric.statistic == "rms":
                continue  # field_differences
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
                        "tolerance": metric.tolerance if metric.tolerance is not None else p.tolerance,
                        "region": region,
                        "n_elements": n_total,
                        "n_items": len(values),
                        "threshold": threshold,
                        "sources": names,
                        "value": metric.reduce(values),
                    }
                )
    return rows


def _state_index(result: FebioResult, time: float | None, tol: float) -> int:
    if time is None:
        return result.n_states - 1
    i = result.state_at(time)
    if abs(result.times[i] - time) > tol:
        raise ValueError(f"{result.path.name}: no state at time {time} (nearest {result.times[i]}); use must points, or set time_tolerance")
    return i


def _wrms(values: np.ndarray, weights: np.ndarray, use: np.ndarray) -> float | None:
    """Weighted RMS of values[use]; None if no items."""
    w = weights[use]
    if w.size == 0 or w.sum() <= 0:
        return None
    return float(np.sqrt(np.sum(w * values[use] ** 2) / w.sum()))


class DifferenceMaps:
    """Collects what `field_differences` compares as cell arrays on the reference
    (finest) level's domains and surfaces (see the module docstring)."""

    def __init__(self, units: UnitSystem) -> None:
        self.units = units
        self.blocks: dict[str, Any] = {}
        self.cell_types: set[str] = set()

    def _block(self, ref: FebioResult, location: str, name: str, p: MeshConvergenceParams) -> Any:
        from ..io.transfer import add_array, block

        if name not in self.blocks:
            if location == "element":
                conn, vtk_type = ref.domains[name].connectivity, ref.domains[name].vtk_type
                self.cell_types.add(ref.domains[name].element_type)
            else:
                conn, vtk_type = ref.surfaces[name].facets, None
                self.cell_types.add("tri3" if conn.shape[1] == 3 else "quad4")
            nodes, inverse = np.unique(conn, return_inverse=True)  # only the block's own points
            self.blocks[name] = block(ref.points[nodes], inverse.reshape(conn.shape), vtk_type)
            for label, t in [("final", None)] if p.times is None else [(f"{t:g}", t) for t in p.times]:
                u = ref.node_data(_state_index(ref, t, p.time_tolerance), "displacement")
                if u is not None:
                    add_array(self.blocks[name], f"displacement_t{label}".replace(".", "_"), u[nodes], "point")
        return self.blocks[name]

    def add(
        self,
        ref: FebioResult,
        name: str,
        metric: FieldMetric,
        time_point: str,
        levels: Sequence[tuple],
        weights: np.ndarray,
        include: np.ndarray,
        p: MeshConvergenceParams,
        gammas: Sequence[np.ndarray],
    ) -> None:
        from ..io.transfer import add_array

        target = self._block(ref, metric.location, name, p)
        unit, names = metric.unit_for(self.units), list(p.levels)

        def put(kind: Literal["value", "diff", "rel_diff", "gamma"], values: np.ndarray, level: str, finer: str | None = None) -> None:
            add_array(target, difference_array(kind, metric.name, time_point, level, finer, unit), values)

        for level, (v, _, mapped, _) in zip(names, levels, strict=True):
            put("value", np.where(mapped, v, np.nan), level)
        for level, finer, gamma in zip(names, names[1:], gammas, strict=False):
            put("gamma", gamma, level, finer)
        for (level, a), (finer, b) in pairwise(zip(names, levels, strict=True)):
            use = _compared(a, b, include)
            diff = np.where(use, b[0] - a[0], np.nan)
            put("diff", diff, level, finer)
            norm = _wrms(b[0], weights, use)
            if norm is not None and norm > p.abs_floor:
                put("rel_diff", diff / norm, level, finer)

    def write(self, path: Path, frame: CoordinateFrame, contains_facial_surface: bool = False) -> MeshMeta:
        from ..io.mesh import vtk_counts_by_dimension
        from ..io.transfer import write_blocks

        write_blocks(path, self.blocks)
        counts = [vtk_counts_by_dimension(b) for b in self.blocks.values()]
        cells: dict[int, int] = {}
        points: dict[int, int] = {}
        for c, pts in counts:
            for d, n in c.items():
                cells[d] = cells.get(d, 0) + n
            for d, n in pts.items():
                points[d] = points.get(d, 0) + n
        return MeshMeta(
            n_points=sum(b.GetNumberOfPoints() for b in self.blocks.values()),
            n_cells=sum(b.GetNumberOfCells() for b in self.blocks.values()),
            cells_by_dimension=dict(sorted(cells.items(), reverse=True)),
            points_by_dimension=dict(sorted(points.items(), reverse=True)),
            cell_types=sorted(self.cell_types),
            frame=frame,
            structures=sorted(self.blocks),
            contains_facial_surface=contains_facial_surface,
        )


def field_differences(results: Sequence[FebioResult], p: MeshConvergenceParams, maps: DifferenceMaps | None = None) -> list[list[dict[str, Any]]]:
    """rms metrics: every level's field interpolated to the items (cell centres) of the
    reference level, `results[-1]` (the finest), and compared there. One list of rows
    per level, one row per (time point, metric, region).

    On the reference items: a level's `value` is the RMS of its measure over its loaded
    items; the change to another level is the RMS of the difference over the items
    loaded in either level (so a hot spot that moves counts in both places), relative
    to the other level's RMS over the same items. Loaded = |value| >= threshold and
    >= relative_threshold x the reference level's `relative_to` percentile (and
    nonzero before the baseline, with `nonzero_only`). RMS values are weighted by the
    reference items' volume (area), i.e. the L2 norm over the region. Horn exclusion
    applies to the reference items. `maps` collects the compared fields for viewing."""
    from ..io.transfer import block, centres_and_sizes, gradient_norm, probe

    metrics = [m for m in p.metrics if m.statistic == "rms"]
    if not metrics:
        return [[] for _ in results]
    ref = results[-1]
    element_masks, kept_nodes = _included(ref.h5, p)
    blocks: dict[tuple[int, str, str], Any] = {}
    targets: dict[tuple[str, str], tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    probed: dict[tuple, tuple[np.ndarray, np.ndarray, np.ndarray, float]] = {}

    def keys_of(r: FebioResult, metric: FieldMetric, region: str) -> tuple[str, list[str]]:
        """-> (block name, datasets that make up `region`)"""
        if metric.location == "element":
            if region not in r.domains:
                raise KeyError(f"{r.path.name}: no domain {region!r} (has {sorted(r.domains)})")
            if is_spr(metric.variable) and r.domains[region].element_type == "tet4":
                raise ValueError(f"{metric.variable!r} on {region!r}: FEBio's SPR is wrong for tet4; use 'nodal stress' / 'nodal strain'")
            return region, [r.domains[region].dataset]
        base = region if metric.sum_copies else region.split("@")[0]
        if base not in r.surfaces:
            raise KeyError(f"{r.path.name}: no surface {base!r} (has {sorted(r.surfaces)})")
        copies = sorted(r.surfaces[base].copies)
        if not metric.sum_copies:
            return base, [region]
        if not (copies := [c for c in copies if "@" in c]):
            raise KeyError(f"sum_copies: surface {base!r} has no per-interface copies {base}@... in {r.path.name}")
        return base, copies

    def vtk_block(i: int, location: str, name: str) -> Any:
        if (i, location, name) not in blocks:
            r = results[i]
            if location == "element":
                d = r.domains[name]
                blocks[i, location, name] = block(r.points, d.connectivity, d.vtk_type)
            else:
                blocks[i, location, name] = block(r.points, r.surfaces[name].facets)
        return blocks[i, location, name]

    def reference_items(metric: FieldMetric, name: str, datasets: list[str]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Reference cell centres, weights and the horn-exclusion mask (True = use)."""
        if (metric.location, name) not in targets:
            centres, weights = centres_and_sizes(vtk_block(len(results) - 1, metric.location, name))
            use = np.ones(len(centres), dtype=bool)
            if metric.location == "element" and name in element_masks:
                use = element_masks[name]
            elif metric.location == "surface" and (owner := next((d for d in kept_nodes if name.startswith(f"{d}_")), None)):
                use = _surface_mask(ref.h5, datasets[0], kept_nodes[owner])
            targets[metric.location, name] = (centres, weights, use)
        return targets[metric.location, name]

    def field(i: int, metric: FieldMetric, region: str, t: float | None) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
        """Level i's tensors/scalars at the reference items: (values, nonzero, mapped,
        max snap distance)."""
        cache = (i, metric.location, metric.variable, region, metric.sum_copies, metric.interpolation, t)
        if cache in probed:
            return probed[cache]
        r = results[i]
        name, datasets = keys_of(r, metric, region)
        index = _state_index(r, t, p.time_tolerance)
        base = None if p.baseline_time is None else _state_index(r, p.baseline_time, p.time_tolerance)
        if base == index:
            raise ValueError(f"time point {t} is the baseline state itself")
        now, delta = [], []
        for key in datasets:
            a, b = r.raw(index, metric.location, metric.variable, key), r.raw(index, metric.location, metric.variable, key, base)
            if a is None or b is None:
                raise KeyError(
                    f"{metric.location} plot variable {metric.variable!r} has no data for {key!r} in {r.path.name}: add it to febio.model.plot_variables"
                )
            now.append(a)
            delta.append(b)
        values = np.sum(delta, axis=0).reshape(len(delta[0]), -1)
        nonzero = np.any(np.sum(now, axis=0).reshape(len(now[0]), -1) != 0, axis=1)
        centres, _, _ = reference_items(metric, *keys_of(ref, metric, region))
        if i == len(results) - 1 and metric.interpolation == "cell":  # its own items: the values themselves
            out = (values, nonzero, np.ones(len(values), dtype=bool), 0.0)
        else:  # the reference too, so every level is smoothed the same way
            data, location = np.column_stack([values, nonzero]), "cell"
            if is_nodal(metric.variable):
                data, location = r.domains[name].to_nodes(metric.variable, data, len(r.points)), "point"
            pr = probe(vtk_block(i, metric.location, name), data, centres, metric.interpolation, p.snap, location)
            out = (pr.values[:, :-1], pr.values[:, -1] > 0, pr.mapped, pr.max_snap_distance)
        probed[cache] = out
        return out

    def default_regions(metric: FieldMetric) -> list[str]:
        if metric.location == "element":
            if p.regions:
                return p.regions
            return [n for n, d in ref.domains.items() if ref.raw(ref.n_states - 1, "element", metric.variable, d.dataset) is not None]
        if is_derived(metric.variable):
            return sorted(ref.surface_data(ref.n_states - 1, metric.variable, "value"))
        names = [k for s in ref.surfaces.values() for k in s.copies if ref.raw(ref.n_states - 1, "surface", metric.variable, k) is not None]
        return sorted({n.split("@")[0] for n in names if "@" in n}) if metric.sum_copies else sorted(names)

    times: list[tuple[str, float | None]] = [("final", None)] if p.times is None else [(f"{t:g}", t) for t in p.times]
    rows: list[list[dict[str, Any]]] = [[] for _ in results]
    last = len(results) - 1
    for time_point, t in times:
        for metric in metrics:
            threshold = metric.threshold if metric.threshold is not None else p.thresholds.get(metric.variable)
            for region in metric.regions or default_regions(metric):
                _, weights, include = reference_items(metric, *keys_of(ref, metric, region))
                levels = []
                for i in range(len(results)):
                    values, nonzero, mapped, snap = field(i, metric, region, t)
                    v = metric.measure_of(np.where(mapped[:, None], values, 0.0))
                    loaded = mapped.copy()
                    if threshold is not None:
                        loaded &= np.abs(v) >= threshold
                    if metric.nonzero_only:
                        loaded &= nonzero
                    levels.append((v, loaded, mapped, snap))
                cutoff = threshold
                relative = metric.relative_threshold if metric.relative_threshold is not None else p.relative_threshold
                v_ref, loaded_ref = levels[last][0], levels[last][1]
                if relative and (pool := np.abs(v_ref[include & loaded_ref])).size:
                    reference = float(pool.max() if p.relative_to == 100 else np.percentile(pool, p.relative_to))
                    cutoff = max(cutoff or 0.0, relative * reference)
                    levels = [(v, loaded & (np.abs(v) >= cutoff), m, sn) for v, loaded, m, sn in levels]
                gammas: list[np.ndarray] = []  # per pair of levels, NaN where not compared
                passes: list[tuple[float | None, float | None]] = []
                if p.gamma is not None and (pool := np.abs(v_ref[include & loaded_ref])).size:
                    allowed = p.gamma.value * float(pool.max() if p.relative_to == 100 else np.percentile(pool, p.relative_to))
                    target = vtk_block(last, metric.location, keys_of(ref, metric, region)[0])
                    for a, b in pairwise(levels):
                        use = _compared(a, b, include)
                        gammas.append(np.where(use, gamma_index(a[0], b[0], gradient_norm(target, b[0]), p.gamma.distance, allowed), np.nan))
                        passes.append((_fraction(gammas[-1] <= 1, weights, use), _fraction(np.abs(a[0] - b[0]) <= allowed, weights, use)))
                if maps is not None:
                    maps.add(ref, keys_of(ref, metric, region)[0], metric, time_point, levels, weights, include, p, gammas)

                for i, (v, loaded, mapped, snap) in enumerate(levels):
                    finer = (
                        _compare(levels[i], levels[i + 1], weights, include, p.abs_floor) if i < last else (None, None, int((include & loaded).sum()))
                    )
                    finest = _compare(levels[i], levels[last], weights, include, p.abs_floor) if i < last else (None, None, 0)
                    rows[i].append(
                        {
                            "time_point": time_point,
                            "state": _state_index(results[i], t, p.time_tolerance),
                            "time": results[i].times[_state_index(results[i], t, p.time_tolerance)],
                            "baseline_time": p.baseline_time,
                            "metric": metric.name,
                            "variable": metric.variable,
                            "measure": metric.measure,
                            "location": metric.location,
                            "statistic": metric.statistic,
                            "percentile": None,
                            "assessed": metric.assess,
                            "tolerance": metric.tolerance if metric.tolerance is not None else p.tolerance,
                            "region": region,
                            "n_elements": _n_items(results[i], metric, region, keys_of),
                            "n_items": finer[2],
                            "threshold": threshold,
                            "relative_threshold": relative,
                            "cutoff": cutoff,  # the |value| below which items were left out
                            "sources": keys_of(results[i], metric, region)[1],
                            "value": _wrms(v, weights, include & loaded),
                            "interpolation": metric.interpolation,
                            "n_unmapped": int((include & ~mapped).sum()),
                            "max_snap_distance": snap,
                            "rms_diff_to_finer": finer[0],
                            "rms_diff_to_finest": finest[0],
                            "gamma_pass_to_finer": passes[i][0] if i < len(passes) else None,
                            "value_pass_to_finer": passes[i][1] if i < len(passes) else None,
                            "field_rel_change_to_finer": finer[1],
                            "field_rel_diff_to_finest": finest[1],
                        }
                    )
    return rows


def gamma_index(a: np.ndarray, b: np.ndarray, gradient: np.ndarray, distance: float, value: float) -> np.ndarray:
    """Smallest combined distance, in units of the tolerances, between `b` and a field `a`
    that may be shifted: min over d of sqrt((|d| / distance)^2 + ((a - b + g d) / value)^2)
    = |a - b| / sqrt(value^2 + (distance |g|)^2)."""
    return np.abs(a - b) / np.sqrt(value**2 + (distance * gradient) ** 2)


def _fraction(passed: np.ndarray, weights: np.ndarray, use: np.ndarray) -> float | None:
    total = float(weights[use].sum())
    return None if total <= 0 else float(weights[use & passed].sum() / total)


def body_path(result: FebioResult, body: str, axes: Sequence[str], max_rotation: float = 1e-4) -> dict[str, list[float]]:
    """A rigid body's displacement along global axes at every plotted state:
    {time: [...], axis: [...]}. Translation only: its nodes must move alike, to within a
    rotation of `max_rotation` (rad) over the body's size. Joints that hold rotations with a
    penalty let the body turn slightly (knee_contact's femur ~5e-5 rad, a few um)."""
    if body not in result.domains:
        raise KeyError(f"replay: no body {body!r} in {result.path.name} (has {sorted(result.domains)})")
    nodes = result.domains[body].nodes
    tol = max_rotation * float(np.ptp(result.points[nodes], axis=0).max())
    path: dict[str, list[float]] = {"time": list(result.times), **{a: [] for a in axes}}
    for i in range(result.n_states):
        u = result.node_data(i, "displacement")
        if u is None:
            raise KeyError(f"replay: {result.path.name} has no displacement: add it to febio.model.plot_variables")
        if np.ptp(u[nodes], axis=0).max() > tol:
            spread = float(np.ptp(u[nodes], axis=0).max())
            raise ValueError(
                f"replay: {body!r} rotates or deforms at t = {result.times[i]:g} (its nodes' displacements differ by {spread:.3g}, "
                f"allowed {tol:.3g}); only held rotations are supported"
            )
        for a in axes:
            path[a].append(float(u[nodes, "xyz".index(a)].mean()))
    return path


def motion_rows(settled: Sequence[FebioResult], compared: Sequence[FebioResult], p: MeshConvergenceParams) -> list[list[dict[str, Any]]]:
    """`settled_translation` per level, body and time point: of the `replay` bodies (with
    `replay_force`; the compared levels must follow the finest level's path) or of the
    `free_bodies` (`settled` and `compared` are then the same free solves). With
    `criterion: gamma` the settled translation is assessed: its change to the finer level
    (`rms_diff_to_finer`) must stay within `gamma.distance`."""
    rows: list[list[dict[str, Any]]] = [[] for _ in settled]
    last = len(settled) - 1
    times: list[tuple[str, float | None]] = [("final", None)] if p.times is None else [(f"{t:g}", t) for t in p.times]
    replayed = bool(p.replay)
    for body, axes in (p.replay or p.free_bodies).items():
        columns = ["xyz".index(a) for a in axes]
        for time_point, t in times:

            def moved(r: FebioResult, t: float | None = t, body: str = body, axes: list[Any] = axes) -> np.ndarray:
                path = body_path(r, body, axes)
                now = np.array([path[a][_state_index(r, t, p.time_tolerance)] for a in axes])
                if p.baseline_time is None:
                    return now
                return now - np.array([path[a][_state_index(r, p.baseline_time, p.time_tolerance)] for a in axes])

            free = [moved(r) for r in settled]
            for i, r in enumerate(compared if replayed else ()):
                if (off := float(np.linalg.norm(moved(r) - free[last]))) > 1e-2:
                    raise ValueError(
                        f"replay: {body!r} is {off:.3g} off the finest level's path in {list(p.levels)[i]}: does the model use prescribed_motion?"
                    )
            size = float(np.linalg.norm(free[last]))
            for i, r in enumerate(compared):
                index = _state_index(r, t, p.time_tolerance)
                base = {
                    "time_point": time_point,
                    "state": index,
                    "time": r.times[index],
                    "baseline_time": p.baseline_time,
                    "location": "node",
                    "statistic": "motion",
                    "assessed": p.criterion == "gamma",
                    "tolerance": p.tolerance,
                    "region": body,
                    "n_elements": len(r.domains[body].connectivity),
                    "n_items": 1,
                    "sources": [f"{body}:{a}" for a in axes],
                }
                to_finer = float(np.linalg.norm(free[i] - free[i + 1])) if i < last else None
                to_finest = float(np.linalg.norm(free[i] - free[last])) if i < last else None
                norm = float(np.linalg.norm(free[i + 1])) if i < last else 0.0
                rows[i].append(
                    base
                    | {
                        "metric": "settled_translation",
                        "variable": "displacement",
                        "measure": "magnitude",
                        "value": float(np.linalg.norm(free[i])),
                        "rms_diff_to_finer": to_finer,
                        "rms_diff_to_finest": to_finest,
                        "field_rel_change_to_finer": None if to_finer is None or norm <= p.abs_floor else to_finer / norm,
                        "field_rel_diff_to_finest": None if to_finest is None or size <= p.abs_floor else to_finest / size,
                    }
                )
                force = r.raw(index, "element", "rigid force", r.domains[body].dataset) if replayed else None
                if force is not None:
                    value = float(np.linalg.norm(np.ravel(force)[columns]))
                    rows[i].append(
                        base
                        | {
                            "metric": "replay_force",
                            "variable": "rigid force",
                            "measure": "magnitude",
                            "location": "element",
                            "value": value,
                            "assessed": False,
                        }
                    )
    return rows


def rigid_motion(ctx: WorkflowContext, subject: str, hdf5_handle: Path, replay: dict[str, list[str]], out: Path) -> None:
    """Record rigid bodies' paths along their free axes from one (the finest level's)
    result, to prescribe on other meshes (`febio.build_model`, `motion_handle`)."""
    result = ArtifactHandle.read(hdf5_handle).one("hdf5")
    meta = result.metadata
    if not isinstance(meta, SimulationResultMeta):
        raise TypeError(f"expected a simulation_result artifact, got kind={meta.kind!r}")
    if not meta.converged:
        raise ValueError("replay: the finest level's run did not terminate normally, so its path is incomplete")
    with ctx.tracker().activity(
        "rigid_motion", "postprocess", subject_id=ctx.subject_id(subject), parameters={"replay": replay}, code_ref=f"{__name__}:rigid_motion"
    ) as act:
        with FebioResult(act.use(result, role="result")) as r:
            bodies = {body: body_path(r, body, axes) for body, axes in replay.items()}
        motion = {"length_unit": meta.units.length, "time_unit": meta.units.time, "axes": "global, from the original pose", "bodies": bodies}
        path = act.workdir / "rigid_motion.json"
        path.write_text(json.dumps(motion, indent=2))
        description = f"rigid-body displacement paths ({meta.units.length}) of {', '.join(replay)}"
        art = act.produce(path, name="rigid_motion", format=FileFormat.JSON, metadata=GenericMeta(description=description, extra={"replay": replay}))
    ArtifactHandle(activity_id=act.id, artifacts={"motion": art}).write(out)


def _compared(a: tuple, b: tuple, include: np.ndarray) -> np.ndarray:
    """The reference items two levels are compared on: mapped in both, loaded in either."""
    return include & a[2] & b[2] & (a[1] | b[1])


def _compare(a: tuple, b: tuple, weights: np.ndarray, include: np.ndarray, abs_floor: float) -> tuple[float | None, float | None, int]:
    """Two levels' (measure, loaded, mapped, _) at the reference items -> (RMS of the
    difference, relative to b's RMS, items compared): over the items loaded in either."""
    va, vb, use = a[0], b[0], _compared(a, b, include)
    diff, norm = _wrms(va - vb, weights, use), _wrms(vb, weights, use)
    rel = None if diff is None or norm is None or norm <= abs_floor else diff / norm
    return diff, rel, int(use.sum())


def _n_items(r: FebioResult, metric: FieldMetric, region: str, keys_of: Any) -> int:
    """Items of `region` in the level's own mesh."""
    name, _ = keys_of(r, metric, region)
    return len(r.domains[name].connectivity) if metric.location == "element" else len(r.surfaces[name].facets)


def _relative_changes(df: pl.DataFrame, abs_floor: float) -> pl.DataFrame:
    """Tail statistics: from each level's value. rms metrics: the pointwise changes
    computed by `field_differences`."""
    key = ["metric", "region", "time_point"]
    df = df.sort([*key, "level_index"])
    for column in ("field_rel_change_to_finer", "field_rel_diff_to_finest"):
        if column not in df.columns:
            df = df.with_columns(pl.lit(None, dtype=pl.Float64).alias(column))

    def rel(ref: pl.Expr) -> pl.Expr:
        return pl.when(ref.abs() > abs_floor).then((ref - pl.col("value")).abs() / ref.abs())

    rms = pl.col("statistic").is_in(["rms", "motion"])
    return df.with_columns(
        pl.when(rms).then(pl.col("field_rel_change_to_finer")).otherwise(rel(pl.col("value").shift(-1).over(key))).alias("rel_change_to_finer"),
        pl.when(rms).then(pl.col("field_rel_diff_to_finest")).otherwise(rel(pl.col("value").last().over(key))).alias("rel_diff_to_finest"),
    ).drop("field_rel_change_to_finer", "field_rel_diff_to_finest")


def _judge(df: pl.DataFrame, p: MeshConvergenceParams) -> pl.DataFrame:
    """Each row's `criterion` and `margin` (how far it is towards its limit: <= 1 passes),
    and `within_tolerance`. rms metrics: the RMS change over the tolerance, or with
    `criterion: gamma` the failing fraction over the allowed one, (1 - pass) / (1 - pass_rate).
    Settled translations (gamma only): the change over `gamma.distance`. Tail statistics:
    the relative change over the tolerance."""
    for column in ("gamma_pass_to_finer", "rms_diff_to_finer"):
        if column not in df.columns:
            df = df.with_columns(pl.lit(None, dtype=pl.Float64).alias(column))
    relative = pl.col("rel_change_to_finer") / pl.col("tolerance")
    if p.criterion == "gamma":
        assert p.gamma is not None
        allowed_fail = max(1.0 - p.gamma.pass_rate, 1e-12)
        gamma_margin = (1.0 - pl.col("gamma_pass_to_finer")) / allowed_fail
        distance = max(p.gamma.distance, 1e-12)
        criterion = (
            pl.when(pl.col("statistic") == "rms")
            .then(pl.lit("gamma_pass"))
            .when(pl.col("statistic") == "motion")
            .then(pl.lit("settled_change"))
            .otherwise(pl.lit("relative_change"))
        )
        margin = (
            pl.when(pl.col("statistic") == "rms")
            .then(gamma_margin)
            .when(pl.col("statistic") == "motion")
            .then(pl.col("rms_diff_to_finer") / distance)
            .otherwise(relative)
        )
    else:
        criterion = pl.when(pl.col("statistic") == "rms").then(pl.lit("rms_change")).otherwise(pl.lit("relative_change"))
        margin = relative
    df = df.with_columns(criterion.alias("criterion"), margin.alias("margin"))
    return df.with_columns((pl.col("margin") <= 1.0).alias("within_tolerance"))


def _summary(df: pl.DataFrame, levels: list[dict[str, Any]], p: MeshConvergenceParams) -> dict[str, Any]:
    for info in levels:
        rows = df.filter(pl.col("level") == info["level"], pl.col("assessed"), pl.col("margin").is_not_null())
        if rows.is_empty():
            info.update(within_tolerance=None, max_rel_change_to_finer=None, min_gamma_pass_to_finer=None, worst=None)
            continue
        # the one closest to (or furthest over) its own limit decides
        worst = rows.sort("margin").row(-1, named=True)
        fields = rows.filter(pl.col("statistic") == "rms")
        info.update(
            within_tolerance=bool(worst["margin"] <= 1.0),
            max_rel_change_to_finer=rows["rel_change_to_finer"].max(),
            min_gamma_pass_to_finer=None if fields.is_empty() else fields["gamma_pass_to_finer"].min(),
            worst={
                k: worst[k]
                for k in (
                    "metric",
                    "region",
                    "time_point",
                    "value",
                    "unit",
                    "criterion",
                    "margin",
                    "rel_change_to_finer",
                    "tolerance",
                    "gamma_pass_to_finer",
                    "rms_diff_to_finer",
                )
            },
        )
    n = [info["n_elements"] for info in levels]
    metric_tolerances: list[dict[str, Any]] = [
        {"metric": m.name, "regions": m.regions, "tolerance": m.tolerance}
        for m in p.metrics
        if m.assess and m.tolerance is not None and m.tolerance != p.tolerance
    ]
    summary: dict[str, Any] = {
        "criterion": p.criterion,
        "gamma": None if p.gamma is None else p.gamma.model_dump(),
        "tolerance": p.tolerance,
        # assessed metrics judged against another tolerance than the study's
        "metric_tolerances": metric_tolerances,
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
            if p.criterion == "gamma":
                assert p.gamma is not None
                verdict, reason = (
                    "converged",
                    (
                        f"every assessed field has gamma <= 1 on >= {p.gamma.pass_rate:.0%} of its compared volume at the next finer level "
                        f"({p.gamma.value:g} of p{p.relative_to:g} or {p.gamma.distance:g} shift; lowest {info['min_gamma_pass_to_finer']:.1%})"
                    ),
                )
            else:
                limit = f"{p.tolerance:g}" + (
                    f" (or its own tolerance, up to {max(m['tolerance'] for m in metric_tolerances):g})" if metric_tolerances else ""
                )
                verdict, reason = "converged", f"every assessed QoI changes <= {limit} at the next finer level"
        else:
            w = info["worst"]
            if w["criterion"] == "gamma_pass":
                assert p.gamma is not None
                reason = f"gamma pass rate {w['gamma_pass_to_finer']:.1%} < {p.gamma.pass_rate:.0%} ({w['metric']}, {w['region']})"
            elif w["criterion"] == "settled_change":
                assert p.gamma is not None
                reason = f"settled translation of {w['region']} changes {w['rms_diff_to_finer']:.3g} > {p.gamma.distance:g}"
            else:
                reason = f"max relative change {w['rel_change_to_finer']:.3g} > {w['tolerance']:g} ({w['metric']}, {w['region']})"
            verdict = "not_converged"
    summary.update(verdict=verdict, reason=reason)
    return summary


def mesh_convergence(
    ctx: WorkflowContext,
    subject: str,
    hdf5_handles: Sequence[Path],
    params: dict[str, Any],
    out: Path,
    settled_handles: Sequence[Path] | None = None,
) -> None:
    """Compare one subject's QoIs across mesh refinement levels. Handles are given per
    level, in the order of `params["levels"]` (coarse -> fine). Produces a long table
    (one row per level, QoI, region and time point) and a summary with the verdict
    (also stored in the summary artifact's metadata, so it is queryable), and with rms
    metrics the difference maps on the finest mesh. With `replay`, `hdf5_handles` are the
    levels that follow the finest level's path (the last one is the finest itself) and
    `settled_handles` every level's free solve."""
    p = MeshConvergenceParams.model_validate(params)
    if len(hdf5_handles) != len(p.levels):
        raise ValueError(f"need one result handle per level {list(p.levels)}")
    if bool(p.replay) != (settled_handles is not None) or (settled_handles is not None and len(settled_handles) != len(p.levels)):
        raise ValueError("replay needs the free solve of every level (settled_handles), and only replay does")
    tracker = ctx.tracker()
    with tracker.activity(
        "mesh_convergence",
        "verification",
        subject_id=ctx.subject_id(subject),
        parameters=p.model_dump(mode="json"),
        code_ref=f"{__name__}:mesh_convergence",
    ) as act:
        metas, paths = [], []
        for level, result_h in zip(p.levels, read_handles(hdf5_handles), strict=True):
            result = result_h.one("hdf5")
            meta = result.metadata
            if not isinstance(meta, SimulationResultMeta):
                raise TypeError(f"level {level}: expected a simulation_result artifact, got kind={meta.kind!r}")
            metas.append(meta)
            paths.append(act.use(result, role=f"result:{level}"))
        settled = [h.one("hdf5") for h in read_handles(settled_handles or [])]
        settled_paths = [act.use(a, role=f"settled:{level}") for level, a in zip(p.levels, settled, strict=False)]
        extremes = []
        for path in paths:
            if any(is_derived(m.variable) for m in p.metrics if m.statistic != "rms"):
                with FebioResult(path) as r:
                    extremes.append(field_extremes(r, p))
            else:
                with h5py.File(path) as f:
                    extremes.append(field_extremes(f, p))
        differences: list[list[dict[str, Any]]] = [[] for _ in paths]
        maps = DifferenceMaps(metas[-1].units) if p.difference_maps else None
        if any(m.statistic == "rms" for m in p.metrics):  # needs every level's mesh at once
            results: list[FebioResult] = []
            try:
                results.extend(FebioResult(path) for path in paths)
                differences = field_differences(results, p, maps)
            finally:
                for r in results:
                    r.close()
        if p.replay or p.free_bodies:
            opened: list[FebioResult] = []
            try:
                opened.extend(FebioResult(path) for path in ((*settled_paths, *paths) if p.replay else paths))
                free = opened[: len(paths)]
                motion = motion_rows(free, opened[len(paths) :] if p.replay else free, p)
            finally:
                for r in opened:
                    r.close()
            differences = [d + m for d, m in zip(differences, motion, strict=True)]
        frames, levels = [], []
        for i, (level, meta) in enumerate(zip(p.levels, metas, strict=True)):
            rows = extremes[i] + differences[i]
            units = {m.name: m.unit_for(meta.units) for m in p.metrics} | {"settled_translation": meta.units.length, "replay_force": meta.units.force}
            for r in rows:
                r.update(level=level, level_index=i, unit=units[r["metric"]], solver_converged=meta.converged)
            frames.append(pl.DataFrame(rows, infer_schema_length=None))
            n_elements = {r["region"]: r["n_elements"] for r in rows if r["location"] == "element" and r["statistic"] != "motion"}
            levels.append(
                {
                    "level": level,
                    "level_index": i,
                    "solver_converged": meta.converged,
                    # elements in the compared domains (`regions`), not the whole model
                    "n_elements": sum(n_elements.values()),
                }
            )
        df = _judge(_relative_changes(pl.concat(frames, how="diagonal_relaxed"), p.abs_floor), p)
        df = df.with_columns(pl.lit(subject).alias("subject")).sort(["level_index", "metric", "region", "time_point"])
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
        arts = {"table": table, "summary": summary_art}
        if maps is not None and maps.blocks:
            hdf = act.workdir / "mesh_convergence_differences.vtkhdf"
            meta = maps.write(hdf, metas[-1].frame or CoordinateFrame(), metas[-1].contains_facial_surface)
            arts["differences"] = act.produce(hdf, name="mesh_convergence_differences", format=FileFormat.VTKHDF, metadata=meta)
    print(f"mesh convergence {subject}: {summary['verdict']} ({summary['reason']})")
    ArtifactHandle(activity_id=act.id, artifacts=arts).write(out)
