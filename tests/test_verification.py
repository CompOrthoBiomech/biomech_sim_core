"""Mesh convergence (biomech_sim_core.steps.verification) on synthetic FEBio HDF5 results."""

from __future__ import annotations

import json
from pathlib import Path

import h5py
import numpy as np
import polars as pl
import pytest
from pydantic import ValidationError

from biomech_sim_core.catalog import InMemoryCatalog
from biomech_sim_core.catalog.spool import ingest_spool
from biomech_sim_core.knee.meniscus import near_horns
from biomech_sim_core.models import FileFormat, GenericMeta, MeshMeta, SimulationResultMeta, SolverRef, UnitSystem
from biomech_sim_core.steps.verification import (
    FieldMetric,
    MeshConvergenceParams,
    effective_values,
    field_differences,
    field_extremes,
    mesh_convergence,
    principal_values,
)
from biomech_sim_core.workflow import RUN_ID_ENV, ArtifactHandle, WorkflowContext, deep_merge

from .test_knee_meniscus import swept_arc

LEVELS = {"coarse": {"cartilage": {"element_size": 1.4}}, "medium": {}, "fine": {"cartilage": {"element_size": 0.7}}}
#: Tail statistics, assessed (the synthetic results below have no mesh to compare fields on).
TAIL_METRICS = [
    {"variable": variable, "measure": measure, "statistic": statistic, "percentile": q, "assess": q is not None}
    for variable in ("stress", "Lagrange strain")
    for measure, statistic in (("principal_1", "max"), ("principal_3", "min"))
    for q in (None, 99.0, 95.0)
]


def febio_order(m: np.ndarray) -> np.ndarray:
    """3x3 symmetric -> FEBio mat3fs order xx, yy, zz, xy, yz, xz."""
    return np.array([m[0, 0], m[1, 1], m[2, 2], m[0, 1], m[1, 2], m[0, 2]])


def tensors(p1: float, p3: float, n: int = 4) -> np.ndarray:
    """n elements; one has principal values (p1, 0, p3) in a rotated frame, the rest are
    smaller, so max(1st) = p1 and min(3rd) = p3."""
    rng = np.random.default_rng(0)
    out = []
    for i in range(n):
        q, _ = np.linalg.qr(rng.normal(size=(3, 3)))
        scale = 1.0 if i == 0 else 0.5
        out.append(febio_order(q @ np.diag([p1 * scale, 0.0, p3 * scale]) @ q.T))
    return np.array(out)


@pytest.fixture
def ctx(tmp_path, monkeypatch) -> WorkflowContext:
    monkeypatch.delenv(RUN_ID_ENV, raising=False)
    storage = {k: str(tmp_path / k) for k in ("blob_root", "spool_dir", "delta_root", "scratch_root")}
    return WorkflowContext.from_config({"study": {"slug": "verif_test", "title": "t"}, "storage": storage}, workflow_name="t", repo=tmp_path)


def make_level(ctx, tmp_path: Path, level: str, n_cells: int, stress: tuple[float, float], strain: tuple[float, float], converged: bool = True):
    """Mesh + HDF5-result handles for one level: femoral_cartilage (deformable, `n_cells`
    elements in the result) and femur (rigid, 7 elements, zero)."""
    sid = ctx.subject_id("s1")
    with ctx.tracker().activity("mesh", "meshing", subject_id=sid) as act:
        arts = {}
        for s, n in (("femoral_cartilage", n_cells), ("femur", 7)):
            (act.workdir / f"{s}.vtu").write_bytes(f"{level}{s}".encode())
            meta = MeshMeta(n_points=1, n_cells=n, cell_types=["hex8"])
            arts[s] = act.produce(act.workdir / f"{s}.vtu", name=f"{s}_mesh", format=FileFormat.VTU, metadata=meta)
    mesh_h = tmp_path / "handles" / level / "mesh.json"
    ArtifactHandle(activity_id=act.id, artifacts=arts).write(mesh_h)

    h5 = tmp_path / f"{level}.hdf5"
    with h5py.File(h5, "w") as f:
        for state, t, frac in (("0", 0.5, 0.5), ("1", 1.0, 1.0)):
            g = f.create_group(f"states/{state}")
            g.attrs["time"] = [t]
            for var, (p1, p3) in (("stress", stress), ("Lagrange strain", strain)):
                g[f"element_data/{var}/femoral_cartilage"] = tensors(frac * p1, frac * p3, n=n_cells)
                g[f"element_data/{var}/femur"] = np.zeros((7, 6))
    return mesh_h, result_handle(ctx, tmp_path, level, h5, converged)


def result_handle(ctx, tmp_path: Path, level: str, h5: Path, converged: bool = True) -> Path:
    with ctx.tracker().activity("convert", "conversion", subject_id=ctx.subject_id("s1")) as act:
        meta = SimulationResultMeta(solver=SolverRef(name="febio", version="4.13.0"), converged=converged)
        art = act.produce(h5, name="febio_result_hdf5", format=FileFormat.HDF5, metadata=meta)
    hdf5_h = tmp_path / "handles" / level / "hdf5.json"
    ArtifactHandle(activity_id=act.id, artifacts={"hdf5": art}).write(hdf5_h)
    return hdf5_h


def run(ctx, tmp_path, levels: dict[str, tuple], params: dict) -> tuple[pl.DataFrame, dict, ArtifactHandle]:
    handles = [make_level(ctx, tmp_path, name, *spec) for name, spec in levels.items()]
    out = tmp_path / "handles" / "mesh_convergence.json"
    mesh_convergence(ctx, "s1", [m for m, _ in handles], [h for _, h in handles], params, out)
    handle = ArtifactHandle.read(out)
    with ctx.tracker().activity("read", "analysis") as act:
        df = pl.read_parquet(act.use(handle.one("table"), role="table"))
        summary = json.loads(act.use(handle.one("summary"), role="summary").read_text())
    return df, summary, handle


def test_principal_values_use_febio_component_order():
    rng = np.random.default_rng(1)
    q, _ = np.linalg.qr(rng.normal(size=(3, 3)))
    t = febio_order(q @ np.diag([3.0, -1.0, 2.0]) @ q.T)
    np.testing.assert_allclose(principal_values(t[None]), [[3.0, 2.0, -1.0]], atol=1e-12)
    # swapping yz and xz (a wrong component order) changes the principal values
    assert not np.allclose(principal_values(t[[0, 1, 2, 3, 5, 4]][None]), [[3.0, 2.0, -1.0]])


def test_default_metrics_assess_the_rms_change_of_principal_stress_and_strain():
    p = MeshConvergenceParams.model_validate({"levels": LEVELS})
    names = {m.name: m.assess for m in p.metrics}
    assert len(names) == 16
    for var in ("stress", "Lagrange_strain"):
        for tail, principal in (("max", 1), ("min", 3)):
            assert names[f"rms_principal_{principal}_{var}"] is True  # pointwise field change: assessed
            assert names[f"{tail}_principal_{principal}_{var}"] is False  # peaks: reported only
            hi, lo = ("p99", "p95") if tail == "max" else ("p1", "p5")  # names state the percentile taken
            assert names[f"{tail}_{hi}_principal_{principal}_{var}"] is False  # tails: reported only
            assert names[f"{tail}_{lo}_principal_{principal}_{var}"] is False
    with pytest.raises(ValidationError, match="production_level"):
        MeshConvergenceParams.model_validate({"levels": LEVELS, "production_level": "nope"})
    with pytest.raises(ValidationError, match="unit"):
        FieldMetric(variable="fluid flux", measure="principal_1", statistic="max")


def test_converged_production_level(ctx, tmp_path):
    levels = {
        "coarse": (100, (10.0, -20.0), (0.10, -0.20)),
        "medium": (300, (10.8, -21.0), (0.108, -0.21)),
        "fine": (900, (11.0, -21.2), (0.110, -0.212)),
    }
    params = {"levels": LEVELS, "production_level": "medium", "regions": ["femoral_cartilage", "femur"], "metrics": TAIL_METRICS}
    df, summary, handle = run(ctx, tmp_path, levels, params)

    final = df.filter(pl.col("time_point") == "final", pl.col("region") == "femoral_cartilage")
    stress = final.filter(pl.col("metric") == "max_principal_1_stress").sort("level_index")
    np.testing.assert_allclose(stress["value"].to_list(), [10.0, 10.8, 11.0])
    np.testing.assert_allclose(stress["rel_change_to_finer"].to_list()[:2], [0.8 / 10.8, 0.2 / 11.0])
    assert stress["rel_change_to_finer"][2] is None  # finest: nothing finer
    assert stress["within_tolerance"].to_list() == [False, True, None]
    assert stress["n_elements"].to_list() == [100, 300, 900]
    assert set(final.filter(pl.col("variable") == "stress")["unit"]) == {"MPa"}
    assert set(final.filter(pl.col("variable") == "Lagrange strain")["unit"]) == {"1"}
    np.testing.assert_allclose(
        final.filter(pl.col("metric") == "min_principal_3_stress").sort("level_index")["value"].to_list(), [-20.0, -21.0, -21.2]
    )
    # the rigid femur is all zeros: reported, not assessed
    assert df.filter(pl.col("region") == "femur")["rel_change_to_finer"].null_count() == df.filter(pl.col("region") == "femur").height

    assert summary["verdict"] == "converged" and summary["monotonic_refinement"]
    assert [lv["within_tolerance"] for lv in summary["levels"]] == [False, True, None]
    assert [lv["n_elements"] for lv in summary["levels"]] == [107, 307, 907]  # compared domains (incl. femur)
    meta = handle.one("summary").metadata
    assert isinstance(meta, GenericMeta) and meta.extra["verdict"] == "converged"

    cat = InMemoryCatalog()
    ingest_spool(ctx.storage.spool_dir, cat, move=False)
    assert handle.activity_id is not None
    act = cat.get_activity(handle.activity_id)
    assert act.activity_type == "verification"
    roles = {u.role for u in act.inputs}
    assert {"result:coarse", "result:fine", "mesh:medium:femoral_cartilage"} <= roles


def test_not_converged_and_not_assessed(ctx, tmp_path):
    levels: dict[str, tuple] = {
        "coarse": (100, (10.0, -20.0), (0.10, -0.20)),
        "medium": (300, (12.0, -24.0), (0.12, -0.24)),
        "fine": (900, (13.0, -26.0), (0.13, -0.26)),
    }
    _, summary, _ = run(
        ctx, tmp_path / "a", levels, {"levels": LEVELS, "production_level": "medium", "regions": ["femoral_cartilage"], "metrics": TAIL_METRICS}
    )
    assert summary["verdict"] == "not_converged"
    assert summary["levels"][1]["worst"]["region"] == "femoral_cartilage"

    levels["fine"] = (900, (12.0, -24.0), (0.12, -0.24), False)  # FEBio failed at the finest level
    _, summary, _ = run(
        ctx, tmp_path / "b", levels, {"levels": LEVELS, "production_level": "medium", "regions": ["femoral_cartilage"], "metrics": TAIL_METRICS}
    )
    assert summary["verdict"] == "not_assessed" and "fine" in summary["reason"]


def test_compare_at_must_points(ctx, tmp_path):
    levels = {
        "coarse": (100, (10.0, -20.0), (0.10, -0.20)),
        "medium": (300, (10.0, -20.0), (0.10, -0.20)),
        "fine": (900, (10.0, -20.0), (0.10, -0.20)),
    }
    params = {"levels": LEVELS, "production_level": "medium", "regions": ["femoral_cartilage"], "times": [0.5, 1.0], "metrics": TAIL_METRICS}
    df, summary, _ = run(ctx, tmp_path, levels, params)
    assert set(df["time_point"]) == {"0.5", "1"}
    half = df.filter(pl.col("time_point") == "0.5", pl.col("metric") == "max_principal_1_stress")
    np.testing.assert_allclose(half["value"].to_list(), [5.0] * 3)
    assert summary["verdict"] == "converged"

    with pytest.raises(ValueError, match="no state at time 0.75"):
        run(ctx, tmp_path / "x", levels, {**params, "times": [0.75]})


def test_missing_plot_variable_is_explained(ctx, tmp_path):
    levels = {"coarse": (100, (1.0, -1.0), (0.1, -0.1)), "fine": (300, (1.0, -1.0), (0.1, -0.1))}
    params = {"levels": {"coarse": {}, "fine": {}}, "metrics": [{"variable": "effective stress", "measure": "principal_1", "statistic": "max"}]}
    with pytest.raises(KeyError, match="plot_variables"):
        run(ctx, tmp_path, levels, params)


def test_deep_merge_overrides_nested_settings_only():
    base = {"element_type": "hex8", "cartilage": {"element_size": 1.0, "elements_through": 2, "optimize": True}}
    merged = deep_merge(base, {"cartilage": {"element_size": 0.5, "elements_through": 4}})
    assert merged == {"element_type": "hex8", "cartilage": {"element_size": 0.5, "elements_through": 4, "optimize": True}}
    assert base["cartilage"]["element_size"] == 1.0  # not modified


def test_percentiles_take_the_matching_tail():
    values = np.arange(1.0, 101.0)  # 1 .. 100
    peak_max = FieldMetric(variable="stress", measure="principal_1", statistic="max")
    p99_max = FieldMetric(variable="stress", measure="principal_1", statistic="max", percentile=99)
    p95_min = FieldMetric(variable="stress", measure="principal_3", statistic="min", percentile=95)
    assert peak_max.reduce(values) == 100.0
    assert p99_max.reduce(values) == pytest.approx(np.percentile(values, 99))  # upper tail
    assert p95_min.reduce(values) == pytest.approx(np.percentile(values, 5))  # lower tail
    assert p99_max.name == "max_p99_principal_1_stress" and p95_min.name == "min_p5_principal_3_stress" and p95_min.tail_percentile == 5
    with pytest.raises(ValidationError):
        FieldMetric(variable="stress", measure="principal_1", statistic="max", percentile=100)


def test_unassessed_metrics_do_not_decide_the_verdict(ctx, tmp_path):
    """Stress peaks keep growing with refinement (a stress concentration); strain converges."""
    levels = {
        "coarse": (100, (10.0, -20.0), (0.100, -0.200)),
        "medium": (300, (15.0, -30.0), (0.104, -0.208)),
        "fine": (900, (22.0, -44.0), (0.105, -0.210)),
    }
    metrics = [
        {"variable": "stress", "measure": "principal_1", "statistic": "max", "assess": False},
        {"variable": "Lagrange strain", "measure": "principal_1", "statistic": "max", "percentile": 95},
    ]
    params = {"levels": LEVELS, "production_level": "medium", "regions": ["femoral_cartilage"], "metrics": metrics}
    df, summary, _ = run(ctx, tmp_path, levels, params)
    stress = df.filter(pl.col("metric") == "max_principal_1_stress", pl.col("level") == "medium")
    assert stress["within_tolerance"].to_list() == [False] and stress["assessed"].to_list() == [False]
    assert summary["verdict"] == "converged"
    assert summary["levels"][1]["worst"]["metric"] == "max_p95_principal_1_Lagrange_strain"

    metrics[0]["assess"] = True
    _, summary, _ = run(ctx, tmp_path / "b", levels, params)
    assert summary["verdict"] == "not_converged"


def test_horn_exclusion_drops_elements_near_the_horns(tmp_path):
    """A swept meniscus with 10x the stress in the first and last 10% of its arc."""
    points, corners, frac, _ = swept_arc()
    n = len(corners)
    sigma = np.where((frac < 0.1) | (frac > 0.9), 10.0, 1.0)
    stress = np.zeros((n, 6))
    stress[:, 0] = sigma  # uniaxial xx: 1st principal = sigma
    h5 = tmp_path / "meniscus.hdf5"
    with h5py.File(h5, "w") as f:
        nodes = np.zeros(len(points), dtype=[("id", "<i4"), ("x", "<f4"), ("y", "<f4"), ("z", "<f4")])
        nodes["id"] = np.arange(1, len(points) + 1)
        nodes["x"], nodes["y"], nodes["z"] = points.T
        f["meshes/0/nodes"] = nodes
        f["meshes/0/domains/lateral_meniscus"] = np.column_stack([np.arange(1, n + 1), corners]).astype(np.int32)
        g = f.create_group("states/0")
        g.attrs["time"] = [1.0]
        g["element_data/stress/lateral_meniscus"] = stress
    metric = [{"variable": "stress", "measure": "principal_1", "statistic": "max"}]
    base = {"levels": {"a": {}, "b": {}}, "metrics": metric, "regions": ["lateral_meniscus"]}
    with h5py.File(h5) as f:
        (full,) = field_extremes(f, MeshConvergenceParams.model_validate(base))
        (cut,) = field_extremes(
            f, MeshConvergenceParams.model_validate({**base, "horn_exclusion": {"regions": ["lateral_meniscus"], "fraction": 0.1}})
        )
    assert full["value"] == 10.0 and full["n_items"] == full["n_elements"] == n
    assert cut["value"] == 1.0 and cut["n_elements"] == n
    assert cut["n_items"] == n - near_horns(points, corners, 0.1).sum() == n - 2 * 4 * 4 * 3

    with pytest.raises(ValidationError):
        MeshConvergenceParams.model_validate({**base, "horn_exclusion": {"regions": ["lateral_meniscus"], "fraction": 0.5}})


def test_baseline_time_judges_only_the_load_step(tmp_path):
    """Two 'levels' with different initialization preloads but the same load-step
    increment: absolute QoIs differ, increments since the baseline agree."""
    load = tensors(4.0, -6.0, n=50)
    p_abs = MeshConvergenceParams.model_validate({"levels": LEVELS, "regions": ["femoral_cartilage"], "times": [3.0]})
    p_inc = p_abs.model_copy(update={"baseline_time": 2.0})
    out = {}
    for name, preload in (("coarse", 3.0), ("fine", 1.0)):
        with h5py.File(tmp_path / f"{name}.hdf5", "w") as f:
            for state, t, data in (("0", 2.0, tensors(preload, -preload, n=50)), ("1", 3.0, tensors(preload, -preload, n=50) + load)):
                g = f.create_group(f"states/{state}")
                g.attrs["time"] = [t]
                g["element_data/stress/femoral_cartilage"] = data
                g["element_data/Lagrange strain/femoral_cartilage"] = data / 100
            out[name] = {p: {r["metric"]: r["value"] for r in field_extremes(f, params)} for p, params in (("abs", p_abs), ("inc", p_inc))}
    metric = "max_p99_principal_1_stress"
    assert out["coarse"]["abs"][metric] != pytest.approx(out["fine"]["abs"][metric], rel=0.05)
    assert out["coarse"]["inc"][metric] == pytest.approx(out["fine"]["inc"][metric])
    assert all(r == pytest.approx(out["fine"]["inc"][m]) for m, r in out["coarse"]["inc"].items())


def test_baseline_time_must_precede_the_compared_times():
    with pytest.raises(ValidationError, match="baseline_time"):
        MeshConvergenceParams.model_validate({"levels": LEVELS, "times": [2.0, 3.0], "baseline_time": 2.0})


def test_effective_values_are_von_mises_equivalents():
    rng = np.random.default_rng(2)
    q, _ = np.linalg.qr(rng.normal(size=(3, 3)))
    uniaxial = febio_order(q @ np.diag([5.0, 0.0, 0.0]) @ q.T)
    hydrostatic = febio_order(np.eye(3) * 7.0)
    np.testing.assert_allclose(effective_values(np.array([uniaxial, hydrostatic]), "stress"), [5.0, 0.0], atol=1e-12)
    isochoric = febio_order(q @ np.diag([0.02, -0.01, -0.01]) @ q.T)  # uniaxial, incompressible
    np.testing.assert_allclose(effective_values(isochoric[None], "strain"), [0.02], atol=1e-12)

    m = FieldMetric(variable="Lagrange strain", measure="effective", statistic="max", percentile=95)
    assert m.name == "max_p95_effective_Lagrange_strain" and m.unit_for(UnitSystem()) == "1"
    with pytest.raises(ValidationError, match="upper tail"):
        FieldMetric(variable="stress", measure="effective", statistic="min")
    assert FieldMetric(variable="stress", measure="effective", statistic="rms").name == "rms_effective_stress"
    assert FieldMetric(variable="stress", measure="effective", statistic="rms", interpolation="cell").name == "rms_cell_effective_stress"
    with pytest.raises(ValidationError, match="percentile is for tail"):
        FieldMetric(variable="stress", measure="principal_1", statistic="rms", percentile=95)
    with pytest.raises(ValidationError, match="stress or strain"):
        FieldMetric(variable="fluid flux", measure="effective", statistic="max", unit="mm/s")


def contact_result(path: Path, pressures: dict[float, np.ndarray], stress: np.ndarray) -> None:
    """A result with one deformable domain (stress) and one contact surface."""
    with h5py.File(path, "w") as f:
        for state, (t, p) in enumerate(pressures.items()):
            g = f.create_group(f"states/{state}")
            g.attrs["time"] = [t]
            g["element_data/stress/medial_meniscus"] = stress
            g["element_data/stress/medial_tibial_cartilage"] = stress
            g["surface_data/contact pressure/medial_meniscus_inferior"] = p[:, None].astype(np.float32)


def test_metrics_with_their_own_regions_and_contact_pressure(tmp_path):
    """Per-metric regions, and contact pressure over the contact patch only."""
    stress = tensors(4.0, -6.0, n=20)
    patch = np.zeros(100)
    patch[:4] = np.linspace(1.0, 2.0, 4)  # 4% of the surface in contact
    contact_result(tmp_path / "r.hdf5", {1.0: patch * 0.25, 2.0: patch}, stress)
    metrics = [
        {"variable": "stress", "measure": "effective", "statistic": "max", "regions": ["medial_tibial_cartilage"]},
        {"variable": "stress", "measure": "principal_1", "statistic": "max", "regions": ["medial_meniscus"]},
        {"variable": "contact pressure", "measure": "value", "statistic": "max", "percentile": 95, "location": "surface", "nonzero_only": True},
        {"variable": "contact pressure", "measure": "value", "statistic": "max", "percentile": 95, "location": "surface"},
    ]
    params = MeshConvergenceParams.model_validate({"levels": LEVELS, "metrics": metrics, "times": [2.0]})
    with h5py.File(tmp_path / "r.hdf5") as f:
        rows = field_extremes(f, params)
        inc = field_extremes(f, params.model_copy(update={"baseline_time": 1.0}))
    got = {(r["metric"], r["region"]): r for r in rows}
    assert (
        set(got)
        == {
            ("max_effective_stress", "medial_tibial_cartilage"),
            ("max_principal_1_stress", "medial_meniscus"),
            ("max_p95_contact_pressure", "medial_meniscus_inferior"),
        }
        and len(rows) == 4
    )
    assert got[("max_principal_1_stress", "medial_meniscus")]["value"] == pytest.approx(4.0)
    patch_row, whole_row = [r for r in rows if r["variable"] == "contact pressure"]
    assert patch_row["value"] == pytest.approx(np.percentile(patch[:4], 95)) and patch_row["n_items"] == 4
    assert whole_row["value"] == 0.0 and whole_row["n_items"] == whole_row["n_elements"] == 100  # mostly out of contact
    assert patch_row["location"] == "surface" and patch_row["measure"] == "value"
    # since the baseline: the increment over the patch at the compared time
    assert inc[2]["value"] == pytest.approx(np.percentile(0.75 * patch[:4], 95)) and inc[2]["n_items"] == 4

    no_contact = tmp_path / "none.hdf5"
    contact_result(no_contact, {2.0: np.zeros(100)}, stress)
    with h5py.File(no_contact) as f:
        assert field_extremes(f, params)[2]["value"] is None  # no items: null, not assessed


def test_horn_exclusion_drops_the_horn_facets_of_the_meniscus_surfaces(tmp_path):
    points, corners, frac, _ = swept_arc()
    n = len(corners)
    # each element's bottom face (corners 0-3 of the hex) as a quad facet
    facets = np.column_stack([np.arange(1, n + 1), np.full(n, 4), corners[:, :4]]).astype(np.int32)
    pressure = np.where((frac < 0.1) | (frac > 0.9), 10.0, 1.0)
    with h5py.File(tmp_path / "m.hdf5", "w") as f:
        nodes = np.zeros(len(points), dtype=[("id", "<i4"), ("x", "<f4"), ("y", "<f4"), ("z", "<f4")])
        nodes["x"], nodes["y"], nodes["z"] = points.T
        f["meshes/0/nodes"] = nodes
        f["meshes/0/domains/lateral_meniscus"] = np.column_stack([np.arange(1, n + 1), corners]).astype(np.int32)
        f["meshes/0/surfaces/lateral_meniscus_inferior"] = facets
        g = f.create_group("states/0")
        g.attrs["time"] = [1.0]
        g["surface_data/contact pressure/lateral_meniscus_inferior"] = pressure[:, None]
    metric = {"variable": "contact pressure", "measure": "value", "statistic": "max", "location": "surface"}
    params = MeshConvergenceParams.model_validate(
        {"levels": LEVELS, "metrics": [metric], "horn_exclusion": {"regions": ["lateral_meniscus"], "fraction": 0.1}}
    )
    with h5py.File(tmp_path / "m.hdf5") as f:
        (row,) = field_extremes(f, params)
    assert row["value"] == 1.0 and row["n_items"] == n - near_horns(points, corners, 0.1).sum()


def test_sum_copies_totals_a_surface_over_its_interfaces(tmp_path):
    """Femoral cartilage touched by the tibial cartilage on some facets and by the
    meniscus on others (and both on one): the total is the facet-wise sum."""
    facets = np.column_stack([np.arange(1, 11), np.full(10, 4), np.arange(40).reshape(10, 4)]).astype(np.int32)
    by_tibia = np.array([0, 0, 0, 0, 0, 0, 5, 6, 7, 8.0])
    by_meniscus = np.array([1, 2, 0, 0, 0, 0, 1, 0, 0, 0.0])
    with h5py.File(tmp_path / "r.hdf5", "w") as f:
        for other, p in (("tibial", by_tibia), ("meniscus", by_meniscus)):
            f[f"meshes/0/surfaces/femoral@{other}"] = facets
        f["meshes/0/surfaces/tibial@femoral"] = facets
        g = f.create_group("states/0")
        g.attrs["time"] = [1.0]
        for other, p in (("tibial", by_tibia), ("meniscus", by_meniscus)):
            g[f"surface_data/contact pressure/femoral@{other}"] = p[:, None]
        g["surface_data/contact pressure/tibial@femoral"] = by_tibia[:, None]
    metric = {"variable": "contact pressure", "measure": "value", "statistic": "max", "location": "surface", "nonzero_only": True}
    params = MeshConvergenceParams.model_validate({"levels": LEVELS, "metrics": [{**metric, "sum_copies": True}]})
    with h5py.File(tmp_path / "r.hdf5") as f:
        rows = {r["region"]: r for r in field_extremes(f, params)}
    assert set(rows) == {"femoral", "tibial"}  # every surface with copies
    assert rows["femoral"]["sources"] == ["femoral@meniscus", "femoral@tibial"]
    assert rows["femoral"]["value"] == 8.0 and rows["femoral"]["n_items"] == 6  # 6.0 + 1.0 on facet 6 < 8.0
    assert rows["tibial"]["n_items"] == 4

    with pytest.raises(ValidationError, match="surface metrics"):
        FieldMetric(variable="stress", measure="principal_1", statistic="max", sum_copies=True)
    with h5py.File(tmp_path / "r.hdf5", "a") as f:
        ds = f["meshes/0/surfaces/femoral@meniscus"]
        assert isinstance(ds, h5py.Dataset)
        ds[0, 2] = 99  # different facets
    with h5py.File(tmp_path / "r.hdf5") as f, pytest.raises(ValueError, match="same facets"):
        field_extremes(f, params)


def test_threshold_leaves_out_near_zero_items_before_the_percentile(tmp_path):
    """Mostly unloaded domain: the percentile describes the loaded items once near-zero
    ones are left out; a metric's own threshold overrides the per-variable default."""
    loaded = np.linspace(-6.0, -2.0, 6)  # 3rd principal stress of the loaded elements
    p3 = np.concatenate([np.full(114, -0.01), loaded])  # 95% near zero, like a mostly unloaded cartilage
    stress = np.stack([febio_order(np.diag([0.0, 0.0, v])) for v in p3])
    contact_result(tmp_path / "r.hdf5", {2.0: np.zeros(100)}, stress)
    base = {"variable": "stress", "measure": "principal_3", "statistic": "min", "percentile": 95, "regions": ["medial_tibial_cartilage"]}
    params = MeshConvergenceParams.model_validate(
        {"levels": LEVELS, "times": [2.0], "thresholds": {"stress": 0.05}, "metrics": [base, base | {"threshold": 0.0}]}
    )
    with h5py.File(tmp_path / "r.hdf5") as f:
        filtered, everything = field_extremes(f, params)
    assert filtered["threshold"] == 0.05 and filtered["n_items"] == 6 and filtered["n_elements"] == 120
    assert filtered["value"] == pytest.approx(np.percentile(loaded, 5))
    assert everything["n_items"] == 120 and everything["value"] == pytest.approx(np.percentile(p3, 5))
    assert everything["value"] > filtered["value"] + 3  # the unloaded 95% pulled the tail towards zero


# -- pointwise (rms) comparison on hex-cube meshes ------------------------------------


def cube(n: int, size: float = 1.0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """n^3 hex8 elements filling [0, size]^3: points, connectivity (VTK/FEBio order) and
    the z = 0 face as quads."""
    g = np.linspace(0.0, size, n + 1)
    points = np.stack(np.meshgrid(g, g, g, indexing="ij"), -1).reshape(-1, 3)

    def idx(i, j, k):
        return (i * (n + 1) + j) * (n + 1) + k

    i, j, k = (a.ravel() for a in np.meshgrid(*(np.arange(n),) * 3, indexing="ij"))
    hexes = np.column_stack(
        [
            idx(i, j, k),
            idx(i + 1, j, k),
            idx(i + 1, j + 1, k),
            idx(i, j + 1, k),
            idx(i, j, k + 1),
            idx(i + 1, j, k + 1),
            idx(i + 1, j + 1, k + 1),
            idx(i, j + 1, k + 1),
        ]
    )
    i, j = (a.ravel() for a in np.meshgrid(np.arange(n), np.arange(n), indexing="ij"))
    quads = np.column_stack([idx(i, j, 0), idx(i + 1, j, 0), idx(i + 1, j + 1, 0), idx(i, j + 1, 0)])
    return points, hexes, quads


def cube_result(path: Path, n: int, stress, pressure=None, size: float = 1.0) -> Path:
    """A pyfebio-layout result of one cube: `stress(centres) -> (n,)` as uniaxial xx
    Cauchy stress of domain `cartilage` and, optionally, `pressure(facet centres)` as
    contact pressure on `cartilage_bottom@tibia` and `cartilage_bottom@meniscus`
    (half each). State 0 (t = 1) is unloaded, state 1 (t = 2) loaded."""
    points, hexes, quads = cube(n, size)
    with h5py.File(path, "w") as f:
        nodes = np.zeros(len(points), dtype=[("id", "<i4"), ("x", "<f8"), ("y", "<f8"), ("z", "<f8")])
        nodes["id"] = np.arange(1, len(points) + 1)
        nodes["x"], nodes["y"], nodes["z"] = points.T
        f["meshes/0/nodes"] = nodes
        f["meshes/0/domains/cartilage"] = np.column_stack([np.arange(1, len(hexes) + 1), hexes])
        f["meshes/0/domains/cartilage"].attrs.update(etype=[0], id=[1])
        facets = np.column_stack([np.arange(1, len(quads) + 1), np.full(len(quads), 4), quads])
        for copy in ("tibia", "meniscus"):
            f[f"meshes/0/surfaces/cartilage_bottom@{copy}"] = facets
        for state, t, scale in (("0", 1.0, 0.0), ("1", 2.0, 1.0)):
            g = f.create_group(f"states/{state}")
            g.attrs["time"] = [t]
            sigma = np.zeros((len(hexes), 6))
            sigma[:, 0] = scale * stress(points[hexes].mean(1))
            g["element_data/stress/cartilage"] = sigma
            if pressure is not None:
                for copy in ("tibia", "meniscus"):
                    g[f"surface_data/contact pressure/cartilage_bottom@{copy}"] = (0.5 * scale * pressure(points[quads].mean(1)))[:, None]
    return path


def compare(paths: list[Path], metrics: list[dict], **params) -> dict[tuple[str, str], list[dict]]:
    """field_differences + field_extremes -> (metric, region) -> one row per level."""
    from biomech_sim_core.io.febio_result import FebioResult

    p = MeshConvergenceParams.model_validate({"levels": {f"l{i}": {} for i in range(len(paths))}, "metrics": metrics, "times": [2.0], **params})
    results = [FebioResult(path) for path in paths]
    try:
        rows = field_differences(results, p)
        rows = [r + field_extremes(res.h5, p) for r, res in zip(rows, results, strict=True)]
    finally:
        for r in results:
            r.close()
    out: dict[tuple[str, str], list[dict]] = {}
    for level_rows in rows:
        for r in level_rows:
            out.setdefault((r["metric"], r["region"]), []).append(r)
    return out


def smooth(c: np.ndarray) -> np.ndarray:
    return 1.0 + np.sin(np.pi * c[:, 0]) * np.cos(0.5 * np.pi * c[:, 1])


def test_rms_change_of_a_smooth_field_falls_with_refinement(ctx, tmp_path):
    """Every level's field is interpolated to the finest mesh; the RMS change to the next
    finer level falls as the mesh is refined, and the verdict uses it."""
    levels = {name: n for name, n in (("coarse", 4), ("medium", 8), ("fine", 16))}
    handles = []
    for name, n in levels.items():
        h5 = cube_result(tmp_path / f"{name}.hdf5", n, smooth)
        mesh_h = tmp_path / "handles" / name / "mesh.json"
        ArtifactHandle(activity_id=None, artifacts={}).write(mesh_h)
        handles.append((mesh_h, result_handle(ctx, tmp_path, name, h5)))
    metrics = [
        {"variable": "stress", "measure": "principal_1", "statistic": "rms"},
        {"variable": "stress", "measure": "principal_1", "statistic": "rms", "interpolation": "cell"},
        {"variable": "stress", "measure": "principal_1", "statistic": "max", "percentile": 95, "assess": False},
    ]
    params = {"levels": LEVELS, "production_level": "medium", "metrics": metrics, "times": [2.0], "baseline_time": 1.0, "tolerance": 0.1}
    out = tmp_path / "handles" / "mesh_convergence.json"
    mesh_convergence(ctx, "s1", [m for m, _ in handles], [h for _, h in handles], params, out)
    handle = ArtifactHandle.read(out)
    with ctx.tracker().activity("read", "analysis") as act:
        df = pl.read_parquet(act.use(handle.one("table"), role="table"))
        summary = json.loads(act.use(handle.one("summary"), role="summary").read_text())

    point = df.filter(pl.col("metric") == "rms_principal_1_stress").sort("level_index")
    cell = df.filter(pl.col("metric") == "rms_cell_principal_1_stress").sort("level_index")
    a, b, last = point["rel_change_to_finer"].to_list()
    assert last is None and 0 < b < a < 0.1  # falls with refinement
    assert all(c > pt for c, pt in zip(cell["rel_change_to_finer"].to_list()[:2], [a, b], strict=True))  # piecewise constant: larger
    assert point["n_unmapped"].to_list() == [0, 0, 0] and point["interpolation"].to_list() == ["point"] * 3
    assert point["n_elements"].to_list() == [64, 512, 4096]  # each level's own mesh
    assert point["rms_diff_to_finer"][0] > 0 and point["rel_diff_to_finest"][1] == pytest.approx(b)
    assert set(df["statistic"]) == {"rms", "max"}
    assert summary["levels"][1]["worst"]["metric"] == "rms_cell_principal_1_stress"
    assert summary["verdict"] == "converged"  # medium: 2.1% (point), 3.8% (cell) <= 10%
    assert [lv["n_elements"] for lv in summary["levels"]] == [64, 512, 4096]


def test_rms_sees_a_hot_spot_that_moves(tmp_path):
    """Two levels with the same distribution of values (mirrored hot spot): the
    percentiles agree exactly, the pointwise RMS change does not."""

    def hot(x0):
        return lambda c: 10.0 * np.exp(-((c[:, 0] - x0) ** 2) / 0.02)

    paths = [cube_result(tmp_path / "a.hdf5", 8, hot(0.2)), cube_result(tmp_path / "b.hdf5", 8, hot(0.8))]
    rows = compare(
        paths,
        [
            {"variable": "stress", "measure": "principal_1", "statistic": "rms", "interpolation": "cell"},
            {"variable": "stress", "measure": "principal_1", "statistic": "max", "percentile": 95},
        ],
    )
    coarse_p95, fine_p95 = (r["value"] for r in rows[("max_p95_principal_1_stress", "cartilage")])
    assert coarse_p95 == pytest.approx(fine_p95)
    coarse, fine = rows[("rms_cell_principal_1_stress", "cartilage")]
    assert coarse["field_rel_change_to_finer"] > 1.0 and coarse["value"] == pytest.approx(fine["value"])


def test_rms_leaves_out_items_near_zero_in_both_levels(tmp_path):
    """Half the cube unloaded in both levels: those items are not compared; a level that
    loads items the other does not still counts them."""

    def half(c):
        return np.where(c[:, 0] > 0.5, 2.0 + c[:, 0], 0.0)

    def less(c):
        return np.where(c[:, 0] > 0.75, 2.0 + c[:, 0], 0.0)

    metric = {"variable": "stress", "measure": "principal_1", "statistic": "rms", "interpolation": "cell"}
    rows = compare([cube_result(tmp_path / "a.hdf5", 4, half), cube_result(tmp_path / "b.hdf5", 8, half)], [metric], thresholds={"stress": 0.05})
    coarse, fine = rows[("rms_cell_principal_1_stress", "cartilage")]
    centres = cube(8)[0][cube(8)[1]].mean(1)
    loaded = centres[:, 0] > 0.5
    assert coarse["n_items"] == loaded.sum() == 256 and fine["n_items"] == 256
    assert coarse["field_rel_change_to_finer"] < 0.1
    assert fine["value"] == pytest.approx(np.sqrt(np.mean((2.0 + centres[loaded, 0]) ** 2)))
    # the finer level unloads x in (0.5, 0.75]: compared there too (loaded in the coarse level)
    rows = compare([cube_result(tmp_path / "c.hdf5", 4, half), cube_result(tmp_path / "d.hdf5", 8, less)], [metric], thresholds={"stress": 0.05})
    coarse, _ = rows[("rms_cell_principal_1_stress", "cartilage")]
    assert coarse["n_items"] == 256 and coarse["field_rel_change_to_finer"] > 0.5


def test_rms_contact_pressure_over_either_levels_patch(tmp_path):
    """Surface metric with per-interface copies summed: facets in contact in either
    level are compared."""

    def patch(x0):
        return lambda c: np.where(np.abs(c[:, 0] - x0) < 0.25, 3.0, 0.0)

    metric = {"variable": "contact pressure", "measure": "value", "location": "surface", "nonzero_only": True, "sum_copies": True}
    paths = [cube_result(tmp_path / "a.hdf5", 4, smooth, patch(0.5)), cube_result(tmp_path / "b.hdf5", 8, smooth, patch(0.5))]
    coarse, fine = compare(paths, [metric | {"statistic": "rms", "interpolation": "cell"}])[("rms_cell_contact_pressure", "cartilage_bottom")]
    assert coarse["sources"] == ["cartilage_bottom@meniscus", "cartilage_bottom@tibia"]
    assert fine["value"] == pytest.approx(3.0) and coarse["field_rel_change_to_finer"] == pytest.approx(0.0, abs=1e-12)
    assert coarse["n_items"] == 32  # 4 of 8 columns x 8 rows of the finer facets
    paths[1] = cube_result(tmp_path / "c.hdf5", 8, smooth, patch(0.75))  # the patch moved
    coarse, _ = compare(paths, [metric | {"statistic": "rms", "interpolation": "cell"}])[("rms_cell_contact_pressure", "cartilage_bottom")]
    assert coarse["n_items"] > 32 and coarse["field_rel_change_to_finer"] > 0.5


def test_rms_snaps_items_just_outside_a_coarser_mesh(tmp_path):
    """The finest mesh reaches beyond the coarser one (a curved boundary the coarser
    faceting cuts off): items within `snap` x the coarser element size take its
    closest point, the rest are unmapped and left out."""
    paths = [cube_result(tmp_path / "a.hdf5", 4, smooth), cube_result(tmp_path / "b.hdf5", 8, smooth, size=1.25)]
    metric = {"variable": "stress", "measure": "principal_1", "statistic": "rms"}
    coarse, fine = compare(paths, [metric])[("rms_principal_1_stress", "cartilage")]
    points, hexes, _ = cube(8, 1.25)
    outside = np.linalg.norm(np.maximum(points[hexes].mean(1) - 1.0, 0.0), axis=1)
    assert coarse["n_unmapped"] == (outside > 0.5 * 0.25 + 1e-9).sum() > 0 and fine["n_unmapped"] == 0
    assert 0 < coarse["max_snap_distance"] <= 0.125
    assert coarse["n_items"] == len(hexes) - coarse["n_unmapped"]


def test_relative_threshold_leaves_out_low_values_relative_to_the_reference_p99(tmp_path):
    """One cut-off per region from the finest level's 99th percentile of |value|, for
    every level; on top of the absolute threshold."""

    def ramp(c):
        return 10.0 * c[:, 0]

    paths = [cube_result(tmp_path / "a.hdf5", 4, ramp), cube_result(tmp_path / "b.hdf5", 8, ramp)]
    metric = {"variable": "stress", "measure": "principal_1", "statistic": "rms", "interpolation": "cell"}
    coarse, fine = compare(paths, [metric], relative_threshold=0.5)[("rms_cell_principal_1_stress", "cartilage")]
    values = ramp(cube(8)[0][cube(8)[1]].mean(1))
    cutoff = 0.5 * np.percentile(values, 99)
    assert coarse["cutoff"] == fine["cutoff"] == pytest.approx(cutoff) and coarse["relative_threshold"] == 0.5
    # compared where either level is >= the cut-off (cell values of the coarse level reach lower x)
    coarse_at_fine = np.repeat(np.repeat(np.repeat(ramp(cube(4)[0][cube(4)[1]].mean(1)).reshape(4, 4, 4), 2, 0), 2, 1), 2, 2).ravel()
    assert coarse["n_items"] == ((values >= cutoff) | (coarse_at_fine >= cutoff)).sum() < len(values)
    # the metric's own value wins, max as the reference, and an absolute threshold above it wins
    (row, _) = compare(paths, [metric | {"relative_threshold": 0.2}], relative_threshold=0.5, relative_to=100)[
        ("rms_cell_principal_1_stress", "cartilage")
    ]
    assert row["cutoff"] == pytest.approx(0.2 * values.max())
    (row, _) = compare(paths, [metric], relative_threshold=0.01, thresholds={"stress": 3.0})[("rms_cell_principal_1_stress", "cartilage")]
    assert row["cutoff"] == 3.0
    with pytest.raises(ValidationError, match="relative_threshold is for rms"):
        FieldMetric(variable="stress", measure="principal_1", statistic="max", relative_threshold=0.1)
