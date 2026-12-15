"""Dashboard (ADR-0014): catalog search/tree/lineage (`catalog.browse`), study loading
from spools and handles, and the trame app driven without a browser."""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

import numpy as np
import pytest

from biomech_sim_core.catalog.browse import trigram_score


def test_trigram_score_ranks_verbatim_terms_and_tolerates_typos():
    text = "febio_result_hdf5 mesh_convergence/knee001/h0_5"
    assert trigram_score("h0_5", text) == 1.0
    assert 0.0 < trigram_score("h0_5", "mesh_convergence/knee001/h0_7") < 1.0  # only "h0"
    assert trigram_score("kneemsh", "kneemesh_mesh") > 0.5 > trigram_score("kneemsh", "run_febio")
    assert trigram_score("", text) == 0.0


def test_studies_tree_search_and_lineage(study):
    from biomech_sim_core.dashboard.results import Studies

    studies = Studies.load([study])
    b = studies.browser()
    [root] = b.tree()
    assert root.title == "demo — Demo knee"
    stages = {n.title: n for n, _ in root.walk() if n.kind == "stage"}
    assert set(stages) == {"ingest_segmentation", "xplt_to_hdf5"}
    [current] = stages["xplt_to_hdf5"].children  # the superseded run is hidden
    assert current.current and current.title == "febio_result_hdf5 [hdf5]"
    [stage_all] = [n for n, _ in b.tree(superseded=True)[0].walk() if n.title == "xplt_to_hdf5"]
    assert [c.current for c in stage_all.children] == [True, False]  # newest first

    hits = b.search("knee007 hdf5")
    assert hits[0].node == current.id and hits[0].path[0] == root.id
    assert b.search("nothing like it") == []

    assert current.artifact is not None
    [seg] = b.upstream(current.artifact.id)
    assert seg.name == "segmentation" and len(b.downstream(seg.id)) == 2
    entry = studies.result_entry(current.artifact)
    assert entry is not None and studies.result_entry(seg) is None


def test_conditions_compare_numbers_text_and_labels():
    from biomech_sim_core.catalog.browse import Condition, field_value
    from biomech_sim_core.models import Artifact, FileFormat, MeshMeta

    def mesh(sj: float, **labels: str) -> Artifact:
        meta = MeshMeta(n_points=8, n_cells=1, cell_types=["hex8"], quality={"scaled_jacobian_min": sj})
        return Artifact(
            study_id=UUID(int=1), name="m", digest="sha256:" + "0" * 64, size_bytes=1, format=FileFormat.VTU, metadata=meta, labels=labels
        )

    poor, good = mesh(0.21, structure="medial_meniscus"), mesh(0.6)
    below = Condition("quality.scaled_jacobian_min", "<", 0.3)
    assert below.matches(poor) and not below.matches(good)
    assert Condition("quality.scaled_jacobian_min", ">=", "0.6").matches(good)  # typed text is read as a number
    assert Condition("labels.structure", "contains", "MENISC").matches(poor)
    assert not Condition("labels.structure", "==", "x").matches(good)  # no such label: never matches
    assert Condition("cell_types", "contains", "hex8").matches(good) is False  # lists are not compared
    assert Condition("n_cells", "==", 1).matches(good) and field_value(good, "quality.nope") is None
    with pytest.raises(ValueError, match="unknown operator"):
        Condition("x", "~", 1)  # ty: ignore[invalid-argument-type]


def test_find_filters_current_artifacts_by_kind_and_metadata(study):
    from biomech_sim_core.catalog.browse import Condition
    from biomech_sim_core.dashboard.results import Studies

    b = Studies.load([study]).browser()
    assert b.kinds() == ["other", "simulation_result"]
    fields = b.fields("simulation_result")
    assert fields["converged"] == "bool" and fields["solver.name"] == "text" and "kind" not in fields
    converged = [Condition("converged", "==", "true"), Condition("solver.version", "contains", "4.13")]
    [current] = b.find("simulation_result", converged)
    assert b.current.get(current.id) == "knee007"
    assert len(b.find("simulation_result", converged, superseded=True)) == 2
    assert b.find("simulation_result", [Condition("solver.name", "==", "abaqus")]) == []
    [root] = b.tree(artifacts=[current.id])  # the tree of just the matches
    assert [n.artifact for n, _ in root.walk() if n.artifact] == [current]


def test_dashboard_selects_and_views_a_result(study):
    pytest.importorskip("trame")
    from biomech_sim_core.dashboard.app import Dashboard, study_roots
    from biomech_sim_core.dashboard.results import Studies
    from biomech_sim_core.dashboard.viewer import make_server

    assert study_roots([study.parent]) == [study]
    server = make_server("test_dashboard")
    studies = Studies.load([study])
    dash = Dashboard(studies, server)
    s = server.state
    s.query = "febio_result_hdf5"
    dash.refresh()
    hit = s.hits[0]
    dash.reveal(hit["node"])
    assert s.main == "result" and s.detail["current"] and s.detail["download"] and dash.panel.get("loaded")
    assert dash.panel.get("variable") == "element:stress" and dash.panel.get("visible_domains") == ["block"]
    rows = dict(s.detail_rows)
    assert rows["handle"] == "knee007" and rows["activity"] == "xplt_to_hdf5 (conversion)"
    assert s.upstream_n == 1 and s.upstream[0]["title"].startswith("segmentation")

    # a surface variable shows the surfaces with data instead of the domains, and back
    s[dash.panel.k("variable")] = "surface:contact pressure"
    dash.panel.on_variable()
    assert dash.panel.get("visible_domains") == [] and dash.panel.get("visible_surfaces") == ["side", "top"]
    s[dash.panel.k("variable")] = "element:stress"
    dash.panel.on_variable()
    assert dash.panel.get("visible_domains") == ["block"] and dash.panel.get("visible_surfaces") == []

    art = studies.catalog.artifacts[UUID(s.detail["id"])]
    assert dash.download_name(art) == "febio_result_hdf5__knee007.hdf5"

    # a QoI-style focus: the change since state 0, one region
    dash.panel.focus("element:stress", "xx", 2.0, 1.0, ["block"], label="QoI")
    assert dash.panel.get("time_index") == 1 and dash.panel.get("baseline") == 0
    assert dash.panel.result_view.range == pytest.approx((1.0, 2.0), abs=0.02)  # (2, 4) at t = 2 minus (1, 2) at t = 1 (robust range)

    # the filter: matches listed with the values tested; the tree shows only them
    s.query = ""
    s.filter_kind = "simulation_result"
    dash.set_filter_row(0, "field", "converged")
    dash.set_filter_row(0, "op", "==")
    dash.set_filter_row(0, "value", "true")
    assert s.filter_n == 1 and s.hits[0]["detail"].startswith("converged True · demo / demo_wf")
    assert [i["title"] for i in s.tree_items] == ["demo — Demo knee"]
    dash.set_filter_row(None, "add")
    dash.set_filter_row(1, "field", "solver.name")
    dash.set_filter_row(1, "value", "abaqus")  # op "<" on text: alphabetical, "febio" < "abaqus" is false
    assert s.filter_n == 0 and s.tree_items == []
    dash.set_filter_row(1, "remove")
    assert s.filter_n == 1 and len(s.filter_rows) == 1
    dash.clear_filter()
    assert s.filter_n == -1 and s.filter_kind is None

    dash.reveal(s.upstream[0]["node"])  # follow lineage to the segmentation: no preview for this format
    assert s.main == "" and s.detail["title"] == "segmentation" and not dash.panel.get("loaded")

    dash.reveal(dash._paths[s.selected][1])  # the workflow: its pipeline graph
    assert s.main == "graph" and 'data-stage="xplt_to_hdf5"' in s.graph_svg
    dash.pick_stage("xplt_to_hdf5")
    assert s.selected.startswith("stage:") and s.selected.endswith(":xplt_to_hdf5")


def test_stage_graph_keeps_loops_and_draws_them_back():
    from biomech_sim_core.catalog.browse import StageEdge, StageGraph, StageNode
    from biomech_sim_core.dashboard.graph import layout, to_svg

    t0 = datetime(2026, 1, 1)
    names = ["ingest", "build", "simulate", "compare", "update", "report"]
    nodes = {n: StageNode(n, "other", runs=3, first_run=t0 + timedelta(minutes=i)) for i, n in enumerate(names)}
    chain = [("ingest", "build"), ("build", "simulate"), ("simulate", "compare"), ("compare", "update"), ("update", "build"), ("compare", "report")]
    edges = [StageEdge(a, b, {"x"}, 1) for a, b in chain] + [StageEdge("update", "update", {"state"}, 2)]
    placed, feedback = layout(StageGraph(nodes, edges))
    assert feedback == {("update", "build")}  # the optimisation loop closes here
    xs = {n: p.x for n, p in placed.items()}
    assert xs["ingest"] < xs["build"] < xs["simulate"] < xs["compare"] < xs["update"]
    for vertical in (False, True):
        svg = to_svg(StageGraph(nodes, edges), selected="simulate", vertical=vertical)
        assert svg.count('stroke-dasharray="6 4"') == 2  # loop back + self-loop
        assert svg.count("data-stage=") == len(names) and "viewBox=" in svg
    placed, _ = layout(StageGraph(nodes, edges), vertical=True)
    ys = {n: p.y for n, p in placed.items()}
    assert ys["ingest"] < ys["build"] < ys["simulate"] < ys["compare"] < ys["update"]
    assert ys["report"] == ys["update"]  # same rank, side by side


def test_stage_graph_from_the_catalog(study):
    from biomech_sim_core.catalog.browse import stage_graph
    from biomech_sim_core.dashboard.results import Studies

    studies = Studies.load([study])
    [study_id] = studies.catalog.studies
    g = stage_graph(studies.browser(), study_id)
    assert set(g.nodes) == {"ingest_segmentation", "xplt_to_hdf5"} and g.nodes["xplt_to_hdf5"].runs == 2
    [e] = g.edges
    assert (e.source, e.target, e.count, e.artifacts) == ("ingest_segmentation", "xplt_to_hdf5", 2, {"segmentation"})


def test_text_preview_keeps_the_head_and_tail_of_large_files():
    import io

    from biomech_sim_core.dashboard.preview import read_text

    data = b"".join(f"line {i}\n".encode() for i in range(20_000))
    text, note = read_text(io.BytesIO(data), len(data), limit=10_000)
    assert text.startswith("line 0\n") and text.rstrip().endswith("line 19999") and "bytes not shown" in text and note
    text, note = read_text(io.BytesIO(b'{"a": [1, 2]}'), 13)
    assert text == '{\n  "a": [\n    1,\n    2\n  ]\n}' and note == ""


def test_convergence_rows_put_failing_qois_first():
    pl = pytest.importorskip("polars")
    from biomech_sim_core.dashboard.convergence import qoi_rows, sort_rows

    base = {
        "time_point": "2",
        "time": 2.0,
        "baseline_time": 1.0,
        "variable": "stress",
        "measure": "principal_3",
        "location": "element",
        "unit": "MPa",
    }
    rows = []
    for metric, assessed, changes in (("peak", False, (0.5, None)), ("p95", True, (0.01, None)), ("p99", True, (0.08, None))):
        for level, value, change in (("coarse", -1.0, changes[0]), ("fine", -1.1, changes[1])):
            ok = None if change is None else change <= 0.05
            rows.append(
                base
                | {
                    "metric": metric,
                    "region": "r",
                    "assessed": assessed,
                    "level": level,
                    "value": value,
                    "rel_change_to_finer": change,
                    "within_tolerance": ok,
                }
            )
    out = sort_rows(qoi_rows(pl.DataFrame(rows), ["coarse", "fine"], "coarse"), "change")
    assert [(r["metric"], r["status"]) for r in out] == [("p99", "fail"), ("p95", "pass"), ("peak", "info")]
    assert out[0]["values"] == ["-1", "-1.1"] and out[0]["change_label"] == "8.0%"


def test_tombstone_superseded_then_gc(study, capsys):
    from biomech_sim_core.dashboard.results import Studies
    from biomech_sim_core.maintenance import gc_study, parse_duration

    before = Studies.load([study])
    store = next(iter(before.stores.values()))
    [old] = [a for a in before.catalog.artifacts.values() if a.name == "febio_result_hdf5" and a.id not in before.current]
    n_blobs = len(list(store.iter_digests()))

    gc_study(study, superseded=True, grace=parse_duration("0s"), execute=False, reason="test")  # dry run
    assert "1 superseded artifacts" in capsys.readouterr().out and store.exists(old.digest)
    assert Studies.load([study]).catalog.tombstoned == set()

    gc_study(study, superseded=True, grace=parse_duration("0s"), execute=True, reason="troubleshooting")
    assert not store.exists(old.digest) and len(list(store.iter_digests())) == n_blobs - 1
    after = Studies.load([study])  # the tombstone replays from the spool
    assert after.catalog.tombstoned == {old.id} and after.catalog.tombstone_reasons[old.id] == "troubleshooting"
    assert all(store.exists(after.catalog.artifacts[a].digest) for a in after.current)
    b = after.browser()
    labels = [n.title for root in b.tree(superseded=True) for n, _ in root.walk() if n.artifact is not None and n.artifact.id == old.id]
    assert len(labels) == 1 and labels[0].endswith("discarded")
    assert not any(n.artifact is not None and n.artifact.id == old.id for root in b.tree() for n, _ in root.walk())


def test_robust_range_leaves_out_near_zero_values():
    from biomech_sim_core.dashboard.pipeline import _range

    loaded = np.linspace(1.0, 5.0, 100)
    values = np.concatenate([np.zeros(900), loaded])  # 90% unloaded
    r = _range([values], robust=True)
    assert r is not None
    lo, hi = r
    assert lo == 0.0 and hi == pytest.approx(np.percentile(loaded, 99))  # not dragged to 0 by the unloaded 90%
    assert _range([values], robust=False) == (0.0, 5.0)
    r = _range([-values], robust=True, near_zero=0.5)
    assert r is not None and r[0] == pytest.approx(-np.percentile(loaded, 99))


def test_convergence_rows_by_region_keep_a_regions_tails_together():
    from biomech_sim_core.dashboard.convergence import sort_rows

    def row(metric, region, change):
        return {"metric": metric, "region": region, "variable": "stress", "measure": "principal_3", "status": "pass", "change": change}

    rows = [
        row("min_p5_principal_3_stress", "femoral_cartilage", 0.096),
        row("min_p1_principal_3_stress", "medial_meniscus", 0.096),
        row("min_p1_principal_3_stress", "femoral_cartilage", 0.02),
        row("min_principal_3_stress", "femoral_cartilage", 0.3),
        row("min_p5_principal_3_stress", "medial_meniscus", 0.04),
        row("rms_principal_3_stress", "femoral_cartilage", 0.03),
    ]
    got = [(r["region"], r["metric"].split("_principal")[0]) for r in sort_rows(rows, "region")]
    assert got == [
        ("femoral_cartilage", "rms"),
        ("femoral_cartilage", "min"),
        ("femoral_cartilage", "min_p1"),
        ("femoral_cartilage", "min_p5"),
        ("medial_meniscus", "min_p1"),
        ("medial_meniscus", "min_p5"),
    ]


def test_preview_of_a_signed_array_hides_low_values(tmp_path):
    pytest.importorskip("trame")
    from biomech_sim_core.dashboard.preview import PreviewPanel
    from biomech_sim_core.dashboard.viewer import make_server
    from biomech_sim_core.io.transfer import add_array, block, write_blocks
    from biomech_sim_core.models import Artifact, FileFormat, MeshMeta

    quads = np.array([[i, i + 1, i + 7, i + 6] for i in range(5)])
    points = np.array([[x, y, 0.0] for y in (0.0, 1.0) for x in range(6)])
    blocks = {name: block(points, quads) for name in ("a", "b", "c")}
    add_array(blocks["a"], "rel_diff", np.array([-0.4, -0.1, np.nan, 0.1, 0.2]))
    add_array(blocks["c"], "rel_diff", np.full(5, 0.05))
    path = tmp_path / "maps.vtkhdf"
    write_blocks(path, blocks)
    art = Artifact(
        study_id=UUID(int=1),
        name="maps",
        digest="sha256:" + "0" * 64,
        size_bytes=1,
        format=FileFormat.VTKHDF,
        metadata=MeshMeta(n_points=12, n_cells=10, cell_types=["quad4"]),
    )
    panel = PreviewPanel(make_server("test_preview"))
    panel.load(path, art)
    assert panel.get("visible") == ["a", "b", "c"]  # no array: every (here surface) block
    assert panel.get("message") == "3 of 3 block(s) shown: 36 nodes, 15 cells"  # what is drawn, not the file
    panel._set(array="cell:rel_diff")
    panel.on_array()  # what choosing it in the browser calls (state callbacks need a running server)
    assert panel.get("visible") == ["a", "c"]  # only the blocks with values of it, like the results viewer
    assert panel.get("message") == "2 of 3 block(s) shown: 24 nodes, 10 cells"
    panel._set(array=panel.NONE)
    panel.on_array()
    assert panel.get("visible") == ["a", "b", "c"]
    panel._set(visible=["b"])
    panel.focus("a", "cell:rel_diff", label="where")
    panel.on_array()  # the array's change, arriving after focus(), must not undo its block
    assert panel.get("visible") == ["a"] and panel.get("can_hide") and panel.get("focus") == "where"
    panel._set(robust=False, hide_below=50)
    panel.update()
    assert panel.lut.GetTableRange() == pytest.approx((-0.4, 0.4))  # centred on zero
    assert panel.surfaces["a"].GetInput().GetNumberOfCells() == 2  # |v| >= 0.2, not the NaN
    assert panel.get("message") == "1 of 3 block(s) shown: 8 nodes, 2 cells"  # the two kept quads, apart; hidden cells not counted
    assert panel.outlines["a"].GetVisibility() and not panel.outlines["b"].GetVisibility()
    panel.load(None)
    assert not panel.actors and panel.get("focus") == ""


def test_nested_blocks_keep_every_structure_apart():
    """kneemesh's assembled mesh names every structure's mesh "elements", and a surface
    and its node set alike: read by leaf name alone, they overwrote each other."""
    pytest.importorskip("vtk")
    import vtk

    from biomech_sim_core.dashboard.preview import _leaves, _short_names

    def grid(n_cells: int) -> vtk.vtkUnstructuredGrid:
        g = vtk.vtkUnstructuredGrid()
        points = vtk.vtkPoints()
        for i in range(n_cells):
            points.InsertNextPoint(float(i), 0.0, 0.0)
            g.InsertNextCell(vtk.VTK_VERTEX, 1, [i])
        g.SetPoints(points)
        return g

    def multiblock(children: dict) -> vtk.vtkMultiBlockDataSet:
        mb = vtk.vtkMultiBlockDataSet()
        for i, (name, child) in enumerate(children.items()):
            mb.SetBlock(i, multiblock(child) if isinstance(child, dict) else child)
            mb.GetMetaData(i).Set(vtk.vtkCompositeDataSet.NAME(), name)
        return mb

    tree = multiblock(
        {
            structure: {
                "elements": grid(n),
                "surfaces": {f"{structure}_surface": grid(2)},
                "node_sets": {f"{structure}_surface": grid(1)},
                "only": {f"{structure}_x": grid(1)},
            }
            for structure, n in (("femur", 3), ("tibia", 4))
        }
    )
    leaves = _leaves(tree, ())
    names = _short_names([p for p, _ in leaves])
    assert len(set(names)) == len(leaves) == 8
    assert {"femur/elements", "tibia/elements", "surfaces/femur_surface", "node_sets/femur_surface", "femur_x"} <= set(names)
    sizes = {n: ds.GetNumberOfCells() for n, (_, ds) in zip(names, leaves, strict=True)}
    assert sizes["femur/elements"] == 3 and sizes["tibia/elements"] == 4


def test_shown_nodes_shared_by_blocks_count_once(tmp_path):
    """kneemesh's blocks carry global node ids: a mesh and its surface share nodes."""
    pytest.importorskip("trame")
    from biomech_sim_core.dashboard.preview import PreviewPanel
    from biomech_sim_core.dashboard.viewer import make_server
    from biomech_sim_core.io.transfer import add_array, block, write_blocks
    from biomech_sim_core.models import Artifact, FileFormat, MeshMeta

    points = np.array([[x, y, 0.0] for y in (0.0, 1.0) for x in range(3)])
    blocks = {"mesh": block(points, np.array([[0, 1, 4, 3], [1, 2, 5, 4]])), "edge": block(points[:3], np.array([[0, 1, 2]]))}
    add_array(blocks["mesh"], "node_id", np.arange(1, 7), location="point")
    add_array(blocks["edge"], "node_id", np.arange(1, 4), location="point")  # the mesh's first three nodes
    path = tmp_path / "shared.vtkhdf"
    write_blocks(path, blocks)
    art = Artifact(
        study_id=UUID(int=1),
        name="m",
        digest="sha256:" + "0" * 64,
        size_bytes=1,
        format=FileFormat.VTKHDF,
        metadata=MeshMeta(n_points=9, n_cells=3, cell_types=["quad4"]),
    )
    panel = PreviewPanel(make_server("test_shared_nodes"))
    panel.load(path, art)
    panel._set(visible=["mesh", "edge"])
    panel.update()
    assert panel.get("message") == "2 of 2 block(s) shown: 6 nodes, 3 cells"


def test_block_colours_repeat_the_palette_instead_of_turning_grey(tmp_path):
    """Past the palette's length, blocks used to fall back to grey (the medial meniscus and
    the cartilage of kneemesh's assembled mesh)."""
    pytest.importorskip("trame")
    from biomech_sim_core.dashboard.preview import PALETTE, PreviewPanel, _rgb
    from biomech_sim_core.dashboard.viewer import make_server
    from biomech_sim_core.io.transfer import block, write_blocks
    from biomech_sim_core.models import Artifact, FileFormat, MeshMeta

    points = np.array([[x, y, 0.0] for y in (0.0, 1.0) for x in (0.0, 1.0)])
    names = [f"s{i}" for i in range(len(PALETTE) + 1)]
    path = tmp_path / "many.vtkhdf"
    write_blocks(path, {n: block(points, np.array([[0, 1, 3, 2]])) for n in names})
    art = Artifact(
        study_id=UUID(int=1),
        name="m",
        digest="sha256:" + "0" * 64,
        size_bytes=1,
        format=FileFormat.VTKHDF,
        metadata=MeshMeta(n_points=4, n_cells=1, cell_types=["quad4"]),
    )
    panel = PreviewPanel(make_server("test_colours"))
    panel.load(path, art)
    colours = [panel.actors[n].GetProperty().GetColor() for n in names]
    assert colours[: len(PALETTE)] == [pytest.approx(_rgb(c)) for c in PALETTE]  # one each
    assert colours[-1] == pytest.approx(colours[0])  # then round again, not grey


def test_legend_names_the_shown_blocks_colours(tmp_path):
    """Without an array, a categorical legend gives each shown structure's colour and
    name; with one, the value bar replaces it."""
    pytest.importorskip("trame")
    from biomech_sim_core.dashboard.preview import PALETTE, PreviewPanel, _rgb
    from biomech_sim_core.dashboard.viewer import make_server
    from biomech_sim_core.io.transfer import add_array, block, write_blocks
    from biomech_sim_core.models import Artifact, FileFormat, MeshMeta

    points = np.array([[x, y, 0.0] for y in (0.0, 1.0) for x in (0.0, 1.0)])
    blocks = {n: block(points, np.array([[0, 1, 3, 2]])) for n in ("femur", "tibia", "meniscus")}
    add_array(blocks["tibia"], "rel_diff", np.array([0.3]))
    path = tmp_path / "legend.vtkhdf"
    write_blocks(path, blocks)
    art = Artifact(
        study_id=UUID(int=1),
        name="m",
        digest="sha256:" + "0" * 64,
        size_bytes=1,
        format=FileFormat.VTKHDF,
        metadata=MeshMeta(n_points=4, n_cells=1, cell_types=["quad4"]),
    )
    panel = PreviewPanel(make_server("test_legend"))
    panel.load(path, art)
    entries = panel.legend_entries()
    assert [n for n, _ in entries] == ["femur", "tibia", "meniscus"]
    assert [c for _, c in entries] == [pytest.approx(_rgb(c)) for c in PALETTE[:3]]  # the blocks' own colours
    panel._set(visible=["meniscus", "femur"])
    panel.update()
    assert [n for n, _ in panel.legend_entries()] == ["femur", "meniscus"]  # only what is shown, in block order
    panel._set(array="cell:rel_diff")
    panel.on_array()
    assert panel.legend_entries() == [] and panel.bar.GetVisibility()  # the value bar instead
    panel.load(None)
    assert not panel.legend.GetVisibility()
