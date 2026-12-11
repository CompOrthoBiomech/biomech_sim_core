"""Lazy FEBio result reader + in-memory VTK scene (biomech_sim_core.io.febio_result) and
the dashboard's pipeline, on a synthetic pyfebio-layout HDF5."""

from __future__ import annotations

from pathlib import Path

import h5py
import numpy as np
import pytest

pytest.importorskip("vtk")

from biomech_sim_core.io.febio_result import FebioResult, FebioScene, measure


def write_result(path: Path) -> None:
    """Two hex8 cubes side by side (domain "block"), one unnamed tri3 shell domain
    ("domain2", named by its element set "plate"), and the top face of the first cube
    as two per-interface copies plus a plain surface."""
    xs = np.array([[x, y, z] for z in (0.0, 1.0) for y in (0.0, 1.0) for x in (0.0, 1.0, 2.0)])
    nodes = np.zeros(len(xs) + 3, dtype=[("id", "<i4"), ("x", "<f4"), ("y", "<f4"), ("z", "<f4")])
    pts = np.vstack([xs, [[0, 0, -1], [1, 0, -1], [0, 1, -1]]])
    nodes["id"] = np.arange(1, len(pts) + 1)
    nodes["x"], nodes["y"], nodes["z"] = pts.T
    # node index = z*6 + y*3 + x
    hexes = np.array([[0, 1, 4, 3, 6, 7, 10, 9], [1, 2, 5, 4, 7, 8, 11, 10]])
    top = np.array([[6, 7, 10, 9]])
    with h5py.File(path, "w") as f:
        f["meshes/0/nodes"] = nodes
        d = f.create_dataset("meshes/0/domains/block", data=np.column_stack([[1, 2], hexes]).astype(np.int32))
        d.attrs["etype"], d.attrs["id"] = [0], [1]
        d = f.create_dataset("meshes/0/domains/domain2", data=np.array([[3, 12, 13, 14]], dtype=np.int32))
        d.attrs["etype"], d.attrs["id"] = [4], [2]
        es = f.create_dataset("meshes/0/elementsets/plate", data=np.array([3], dtype=np.int32))
        es.attrs["id"] = [2]
        facets = np.column_stack([[1], [4], top]).astype(np.int32)
        for name in ("top@lid", "top@cap", "side"):
            f[f"meshes/0/surfaces/{name}"] = facets
        for i, t in enumerate((1.0, 2.0)):
            g = f.create_group(f"states/{i}")
            g.attrs["time"] = [t]
            g["node_data/displacement/block"] = np.tile([0.0, 0.0, -0.1 * t], (len(pts), 1))
            stress = np.zeros((2, 6))
            stress[:, 0] = [t, 2 * t]  # uniaxial xx
            g["element_data/stress/block"] = stress
            g["element_data/rigid force/domain2"] = np.array([[0.0, 0.0, 5.0 * t]])
            g["surface_data/contact pressure/top@lid"] = np.array([[3.0 * t]])
            g["surface_data/contact pressure/top@cap"] = np.array([[0.0]])
            g["surface_data/contact pressure/side"] = np.array([[1.0]])


@pytest.fixture
def result_path(tmp_path) -> Path:
    path = tmp_path / "r.hdf5"
    write_result(path)
    return path


def test_reader_parses_the_mesh_and_reads_fields_lazily(result_path):
    with FebioResult(result_path) as r:
        assert r.times == [1.0, 2.0] and r.n_states == 2
        assert set(r.domains) == {"block", "plate"}  # unnamed shell domain named by its element set
        assert r.domains["block"].element_type == "hex8" and r.domains["plate"].rigid_or_shell
        assert r.domains["plate"].dataset == "domain2"
        assert set(r.surfaces) == {"top", "side"} and r.surfaces["top"].copies == {"top@cap": "cap", "top@lid": "lid"}
        names = {(v.location, v.name): v for v in r.variables()}
        assert names[("element", "stress")].measures[0] == "effective"
        assert names[("node", "displacement")].measures == ("magnitude", "x", "y", "z")

        np.testing.assert_allclose(r.element_data(1, "stress", "effective")["block"], [2.0, 4.0])
        np.testing.assert_allclose(r.element_data(1, "stress", "xx")["block"], [2.0, 4.0])
        assert r.element_data(1, "rigid force", "z") == {"plate": pytest.approx([10.0])}
        p = r.surface_data(1, "contact pressure", "value")
        assert p["top"][""] == pytest.approx([6.0]) and p["top"]["lid"] == pytest.approx([6.0]) and p["top"]["cap"] == pytest.approx([0.0])
        assert set(p["side"]) == {""}  # no copies
        np.testing.assert_allclose(r.displaced_points(1)[:, 2] - r.points[:, 2], -0.2, atol=1e-6)
    with pytest.raises(ValueError):
        measure(np.zeros((1, 6)), "fluid flux", "effective")


def test_reader_takes_a_file_object_and_reads_only_what_is_asked(tmp_path):
    """A result read through a file object (e.g. a blob over SMB or HTTP ranges) reads
    the mesh once and then one dataset per (state, variable) asked for."""
    import io

    path = tmp_path / "big.hdf5"
    write_result(path)
    with h5py.File(path, "a") as f:  # a large variable that is never read
        for i in (0, 1):
            f[f"states/{i}/element_data/big/block"] = np.zeros((2, 500_000))

    class Counting(io.FileIO):
        n = 0

        def readinto(self, b):  # type: ignore[override]
            got = super().readinto(b)
            Counting.n += got or 0
            return got

    with FebioResult(io.BufferedReader(Counting(path, "rb"))) as r:
        assert r.element_data(1, "stress", "xx")["block"] == pytest.approx([2.0, 4.0])
    assert path.stat().st_size > 15_000_000 and Counting.n < 1_000_000  # bytes read: well under the 8 MB "big" datasets


def test_hex27_nodes_are_reordered_for_vtk(tmp_path):
    path = tmp_path / "h27.hdf5"
    write_result(path)
    febio_nodes = np.arange(27)
    with h5py.File(path, "a") as f:
        nodes = np.zeros(27, dtype=[("id", "<i4"), ("x", "<f4"), ("y", "<f4"), ("z", "<f4")])
        del f["meshes/0/nodes"], f["meshes/0/domains/block"], f["meshes/0/domains/domain2"]
        f["meshes/0/nodes"] = nodes
        d = f.create_dataset("meshes/0/domains/block", data=np.concatenate([[1], febio_nodes])[None].astype(np.int32))
        d.attrs["etype"], d.attrs["id"] = [9], [1]
    with FebioResult(path) as r:
        conn = r.domains["block"].connectivity[0]
    # FEBio's face-centre nodes 20..23 are VTK's 23, 22, 20, 21 (VTK -> FEBio: 22, 21, 23, 20)
    assert conn[:20].tolist() == list(range(20)) and conn[20:24].tolist() == [23, 21, 20, 22]
    assert conn[[*range(20), 22, 21, 23, 20, 24, 25, 26]].tolist() == list(range(27))


def test_discrete_elements_are_lines_with_their_forces(tmp_path):
    """Ligament fibres (discrete springs) are FEBio line2 elements in their own domain."""
    path = tmp_path / "lig.hdf5"
    write_result(path)
    with h5py.File(path, "a") as f:
        d = f.create_dataset("meshes/0/domains/MCL", data=np.array([[4, 1, 7], [5, 2, 8]], dtype=np.int32))
        d.attrs["etype"], d.attrs["id"] = [5], [3]
        for i in (0, 1):
            f[f"states/{i}/element_data/discrete element force/MCL"] = np.array([[0.0, 0.0, 3.0 * (i + 1)], [0.0, 4.0, 0.0]])
    with FebioResult(path) as r:
        mcl = r.domains["MCL"]
        assert mcl.element_type == "line2" and mcl.vtk_type == 3 and not mcl.rigid_or_shell
        assert mcl.connectivity.tolist() == [[1, 7], [2, 8]]
        assert r.element_data(1, "discrete element force", "magnitude")["MCL"] == pytest.approx([6.0, 4.0])
        assert FebioScene(r).domains["MCL"].GetNumberOfCells() == 2


def test_scene_shares_points_and_attaches_fields(result_path):
    from vtkmodules.util import numpy_support as ns

    with FebioResult(result_path) as r:
        scene = FebioScene(r)
        grid, poly = scene.domains["block"], scene.surfaces["top"]
        assert grid.GetNumberOfCells() == 2 and grid.GetCellType(0) == 12 and poly.GetNumberOfCells() == 1
        assert grid.GetPoints() is poly.GetPoints()
        scene.set_state(1)
        assert grid.GetPoint(6)[2] == pytest.approx(1.0 - 0.2)
        stress = next(v for v in r.variables() if v.name == "stress")
        scene.color_by(1, stress, "effective")
        np.testing.assert_allclose(ns.vtk_to_numpy(grid.GetCellData().GetArray("field")), [2.0, 4.0])
        assert poly.GetCellData().GetArray("field") is None
        pressure = next(v for v in r.variables() if v.name == "contact pressure")
        scene.color_by(1, pressure, "value", copy="cap")
        assert grid.GetCellData().GetArray("field") is None  # previous field removed
        assert ns.vtk_to_numpy(poly.GetCellData().GetArray("field")).tolist() == [0.0]
        disp = next(v for v in r.variables() if v.name == "displacement")
        values = scene.color_by(1, disp, "magnitude")
        assert values["domain:block"] == pytest.approx(np.full(12, 0.2)) and grid.GetPointData().GetArray("field") is not None
        assert values["domain:plate"] == pytest.approx(np.full(3, 0.2))  # each block's own nodes


def test_smoothing_averages_each_blocks_cells_to_its_nodes(result_path):
    from vtkmodules.util import numpy_support as ns

    with FebioResult(result_path) as r:
        scene = FebioScene(r)
        stress = next(v for v in r.variables() if v.name == "stress")
        values = scene.color_by(1, stress, "xx", smooth=True)
        grid = scene.domains["block"]
        assert grid.GetCellData().GetArray("field") is None
        point = ns.vtk_to_numpy(grid.GetPointData().GetArray("field"))
        # x = 0 nodes: cube 1 only (2); x = 1: both cubes (3); x = 2: cube 2 only (4)
        assert point[[0, 1, 2]].tolist() == [2.0, 3.0, 4.0] and point[12:].tolist() == [0.0, 0.0, 0.0]
        assert sorted(values["domain:block"]) == [2.0] * 4 + [3.0] * 4 + [4.0] * 4
        pressure = next(v for v in r.variables() if v.name == "contact pressure")
        values = scene.color_by(1, pressure, "value", smooth=True)
        assert values["surface:top"] == pytest.approx([6.0] * 4) and "domain:block" not in values


def test_pipeline_fits_the_visible_blocks_and_ranges_the_field(result_path):
    import vtk

    from biomech_sim_core.dashboard.pipeline import ResultView
    from biomech_sim_core.dashboard.results import ResultEntry
    from biomech_sim_core.models import UnitSystem
    from biomech_sim_core.storage.local import LocalBlobStore

    store = LocalBlobStore(result_path.parent / "blobs")
    digest, _ = store.put_file(result_path)
    view = ResultView(vtk.vtkRenderer())
    view.load(ResultEntry("r", digest, store, UnitSystem(), True))
    d = view.default_display()
    assert d.domains == {"block"} and d.state == 1  # soft tissue; the shell and surfaces hidden
    d.variable, d.measure, d.robust_range = "element:stress", "effective", False
    view.update(d)
    assert view.range == pytest.approx((2.0, 4.0))
    assert view.scalar_bar.GetTitle() == "stress\neffective\n[MPa]"
    b = view.bounds()
    assert b is not None and b[4] == pytest.approx(-0.2) and b[5] == pytest.approx(0.8)  # block only (not the plate at z = -1)
    d.variable, d.measure, d.surfaces = "surface:contact pressure", "value", {"top"}
    view.update(d)
    assert view.range == pytest.approx((5.5, 6.5))  # one value: widened around it
    assert view.copies("surface:contact pressure") == ["", "cap", "lid"]
    view.close()


def test_rendered_surfaces_are_smooth_shaded_and_follow_the_state(result_path):
    """Point normals soften the triangulated quads; they are recomputed when the points
    move (deformed states), and the colouring arrays pass through."""
    import vtk
    from vtkmodules.util import numpy_support as ns

    from biomech_sim_core.dashboard.pipeline import ResultView
    from biomech_sim_core.dashboard.results import ResultEntry
    from biomech_sim_core.models import UnitSystem
    from biomech_sim_core.storage.local import LocalBlobStore

    store = LocalBlobStore(result_path.parent / "blobs")
    digest, _ = store.put_file(result_path)
    view = ResultView(vtk.vtkRenderer())
    view.load(ResultEntry("r", digest, store, UnitSystem(), True))
    d = view.default_display()
    d.variable, d.measure = "element:stress", "effective"
    view.update(d)

    def drawn() -> vtk.vtkPolyData:
        mapper = view.actors["domain:block"].GetMapper()
        mapper.Update()
        return mapper.GetInput()

    poly = drawn()
    assert poly.GetPointData().GetNormals() is not None and poly.GetNumberOfCells() == 10  # the two cubes' outer quads
    assert poly.GetCellData().GetArray("field") is not None  # the colouring array still arrives
    before = ns.vtk_to_numpy(poly.GetPointData().GetNormals()).copy()
    assert view.scene is not None
    view.scene.points.SetPoint(6, 0.0, 0.0, 3.0)  # lift a top corner, as a deformed state moves points
    view.scene.points.Modified()
    after = ns.vtk_to_numpy(drawn().GetPointData().GetNormals())
    assert after.shape != before.shape or not np.allclose(after, before)  # recomputed, not stale (new sharp edges split more points)
    view.close()


def test_smoothing_toggle_colours_by_the_nodal_field(result_path):
    """Averaging to the nodes moves the field from cells to points. The scalar mode used to
    follow the shading filter's stale output, so the toggle coloured by a field that was
    no longer there: all grey."""
    import vtk

    from biomech_sim_core.dashboard.pipeline import ResultView
    from biomech_sim_core.dashboard.results import ResultEntry
    from biomech_sim_core.io.febio_result import FebioScene
    from biomech_sim_core.models import UnitSystem
    from biomech_sim_core.storage.local import LocalBlobStore

    store = LocalBlobStore(result_path.parent / "blobs")
    digest, _ = store.put_file(result_path)
    view = ResultView(vtk.vtkRenderer())
    view.load(ResultEntry("r", digest, store, UnitSystem(), True))
    d = view.default_display()
    d.variable, d.measure = "element:stress", "effective"
    mapper = view.actors["domain:block"].GetMapper()
    for smooth, mode, data in ((False, vtk.VTK_SCALAR_MODE_USE_CELL_FIELD_DATA, "cell"), (True, vtk.VTK_SCALAR_MODE_USE_POINT_FIELD_DATA, "point")):
        d.smooth = smooth
        view.update(d)
        mapper.Update()  # what a render does
        drawn = mapper.GetInput()
        assert mapper.GetScalarMode() == mode and mapper.GetScalarVisibility()
        assert (drawn.GetPointData() if data == "point" else drawn.GetCellData()).HasArray(FebioScene.ARRAY), smooth
    d.smooth = False  # and back
    view.update(d)
    mapper.Update()
    assert mapper.GetScalarMode() == vtk.VTK_SCALAR_MODE_USE_CELL_FIELD_DATA and mapper.GetInput().GetCellData().HasArray(FebioScene.ARRAY)
    view.close()


def test_preview_blocks_are_smooth_shaded(tmp_path):
    pytest.importorskip("trame")
    from uuid import UUID

    from biomech_sim_core.dashboard.preview import PreviewPanel
    from biomech_sim_core.dashboard.viewer import make_server
    from biomech_sim_core.io.transfer import block, write_blocks
    from biomech_sim_core.models import Artifact, FileFormat, MeshMeta

    points = np.array([[x, y, 0.1 * x * y] for y in (0.0, 1.0, 2.0) for x in (0.0, 1.0, 2.0)])  # a warped quad patch
    quads = np.array([[0, 1, 4, 3], [1, 2, 5, 4], [3, 4, 7, 6], [4, 5, 8, 7]])
    path = tmp_path / "patch.vtkhdf"
    write_blocks(path, {"patch": block(points, quads)})
    art = Artifact(
        study_id=UUID(int=1),
        name="p",
        digest="sha256:" + "0" * 64,
        size_bytes=1,
        format=FileFormat.VTKHDF,
        metadata=MeshMeta(n_points=9, n_cells=4, cell_types=["quad4"]),
    )
    panel = PreviewPanel(make_server("test_shading"))
    panel.load(path, art)
    mapper = panel.actors["patch"].GetMapper()
    mapper.Update()
    assert mapper.GetInput().GetPointData().GetNormals() is not None and mapper.GetInput().GetNumberOfCells() == 4


def test_find_results_lists_hdf5_results_in_the_blob_store(tmp_path, result_path, monkeypatch):
    from biomech_sim_core.dashboard.results import find_results
    from biomech_sim_core.models import FileFormat, SimulationResultMeta, SolverRef
    from biomech_sim_core.workflow import RUN_ID_ENV, ArtifactHandle, WorkflowContext

    monkeypatch.delenv(RUN_ID_ENV, raising=False)
    study = tmp_path / "study"
    (study / "config").mkdir(parents=True)
    (study / "config" / "config.yaml").write_text("storage:\n  blob_root: .biomech_sim/blobs\n")
    storage = {k: str(study / ".biomech_sim" / k.split("_")[0]) for k in ("spool_dir", "delta_root", "scratch_root")}
    ctx = WorkflowContext.from_config(
        {"study": {"slug": "s", "title": "t"}, "storage": {**storage, "blob_root": str(study / ".biomech_sim/blobs")}}, "t", repo=study
    )
    with ctx.tracker().activity("convert", "conversion") as act:
        meta = SimulationResultMeta(solver=SolverRef(name="febio", version="4.13.0"), converged=True)
        art = act.produce(result_path, name="febio_result_hdf5", format=FileFormat.HDF5, metadata=meta)
    ArtifactHandle(activity_id=act.id, artifacts={"hdf5": art}).write(study / "handles" / "s1" / "hdf5.json")
    (study / "handles" / "notes.json").write_text("{}")  # not a handle: skipped
    [entry] = find_results(study)
    with entry.open() as f:
        assert entry.label == "s1" and f.read() == result_path.read_bytes() and entry.converged


def test_spr_variables_are_nodal_per_domain_in_first_use_order(result_path):
    from biomech_sim_core.dashboard.result_panel import is_nodal

    assert is_nodal("SPR Lagrange strain") and is_nodal("SPR-P1 stress") and not is_nodal("stress")
    order = [0, 1, 4, 3, 6, 7, 10, 9, 2, 5, 8, 11]  # as the two hexes first use their nodes
    with h5py.File(result_path, "a") as f:
        x = np.asarray(f["meshes/0/nodes"])["x"][order]
        for i, t in enumerate((1.0, 2.0)):
            f[f"states/{i}/element_data/SPR stress/block"] = np.column_stack([t * x, *np.zeros((5, 12))])
    with FebioResult(result_path) as r:
        assert r.domains["block"].nodes.tolist() == order
        data = r.domain_node_data(1, "SPR stress", baseline=0)
        assert set(data) == {"block"}
        np.testing.assert_allclose(data["block"][:12, 0], r.points[:12, 0])  # (2 - 1) x at every node; 0 elsewhere
        assert not data["block"][12:].any()
        with pytest.raises(ValueError, match="domain_node_data"):
            r.element_data(1, "SPR stress", "xx")
        scene = FebioScene(r)
        [variable] = [v for v in r.variables() if v.name == "SPR stress"]
        shown = scene.color_by(1, variable, "xx")
        assert set(shown) == {"domain:block"} and shown["domain:block"].max() == pytest.approx(4.0)
        assert scene.domains["block"].GetPointData().HasArray(scene.ARRAY) and not scene.domains["block"].GetCellData().HasArray(scene.ARRAY)


def test_nodal_stress_is_averaged_at_the_nodes_of_a_domain(result_path):
    with h5py.File(result_path, "a") as f:
        for i, t in enumerate((1.0, 2.0)):
            v = np.zeros((16, 6))  # two hexes x 8 nodes
            v[:8, 0], v[8:, 0] = t, 3 * t
            f[f"states/{i}/element_data/nodal stress/block"] = v
    with FebioResult(result_path) as r:
        xx = r.domain_node_data(1, "nodal stress")["block"][:, 0]
        x = r.points[:12, 0]
        np.testing.assert_allclose(xx[:12], np.select([x == 0, x == 1], [2.0, 4.0], 6.0))  # shared nodes: the mean
        with pytest.raises(ValueError, match="expected 16"):
            r.domains["block"].to_nodes("nodal stress", np.zeros((2, 6)), len(r.points))


def write_contact_cube(path: Path, sigma: list[float], in_contact: list[float], flip: bool = False) -> None:
    """One hex8 unit cube under a two-copy surface of its top face and a one-facet
    "bottom" surface; a rigid tri3 shell with its own surface. Stress `sigma` (FEBio
    order) at state 1, zero at state 0."""
    pts = np.array([[x, y, z] for z in (0.0, 1.0) for y in (0.0, 1.0) for x in (0.0, 1.0)] + [[0, 0, -1], [1, 0, -1], [0, 1, -1]], dtype=float)
    nodes = np.zeros(len(pts), dtype=[("id", "<i4"), ("x", "<f4"), ("y", "<f4"), ("z", "<f4")])
    nodes["id"] = np.arange(1, len(pts) + 1)
    nodes["x"], nodes["y"], nodes["z"] = pts.T
    top = [4, 5, 7, 6][::-1] if flip else [4, 5, 7, 6]  # winding must not matter
    with h5py.File(path, "w") as f:
        f["meshes/0/nodes"] = nodes
        d = f.create_dataset("meshes/0/domains/cube", data=np.array([[1, 0, 1, 3, 2, 4, 5, 7, 6]], dtype=np.int32))
        d.attrs["etype"], d.attrs["id"] = [0], [1]
        d = f.create_dataset("meshes/0/domains/plate", data=np.array([[2, 8, 9, 10]], dtype=np.int32))
        d.attrs["etype"], d.attrs["id"] = [4], [2]
        for name in ("top@a", "top@b"):
            f[f"meshes/0/surfaces/{name}"] = np.array([[1, 4, *top]], dtype=np.int32)
        f["meshes/0/surfaces/bottom"] = np.array([[1, 4, 0, 1, 3, 2]], dtype=np.int32)
        f["meshes/0/surfaces/plate_surface"] = np.array([[1, 3, 8, 9, 10]], dtype=np.int32)
        for i in range(2):
            g = f.create_group(f"states/{i}")
            g.attrs["time"] = [float(i)]
            g["node_data/displacement/cube"] = np.zeros((len(pts), 3))
            g["element_data/stress/cube"] = np.array([sigma]) * i
            g["surface_data/contact pressure/top@a"] = np.array([[in_contact[0] * i]])
            g["surface_data/contact pressure/top@b"] = np.array([[in_contact[1] * i]])
            g["surface_data/contact pressure/bottom"] = np.array([[0.0]])
            g["surface_data/contact pressure/plate_surface"] = np.array([[1.0]])


@pytest.mark.parametrize("flip", [False, True])
def test_traction_pressure_is_the_normal_traction_of_the_solid_on_facets_in_contact(tmp_path, flip):
    path = tmp_path / "c.hdf5"
    # zz compression 2 and xz shear 0.3 under the top face (normal +z); FEBio's own
    # contact pressure (5) is not used, only where it is nonzero.
    write_contact_cube(path, [0.5, 0.7, -2.0, 0.1, 0.0, 0.3], [5.0, 0.0], flip)
    with FebioResult(path) as r:
        assert "traction pressure" in {v.name for v in r.variables() if v.location == "surface"}
        assert r.traction_pressure(1, "top") == pytest.approx([2.0])
        assert r.traction_pressure(1, "top", tangential=True) == pytest.approx([0.3])
        assert r.traction_pressure(1, "bottom") == pytest.approx([0.0])  # not in contact
        assert r.traction_pressure(1, "plate_surface") is None  # no solid under a rigid shell
        raw = r.raw(1, "surface", "traction pressure", "top", baseline=0)
        assert raw is not None and raw.shape == (1, 1)
        data = r.surface_data(1, "traction pressure", "value")
        assert set(data) == {"top", "bottom"} and data["top"][""] == pytest.approx([2.0])
