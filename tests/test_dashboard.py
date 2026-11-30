"""Dashboard (ADR-0014): catalog search/tree/lineage (`catalog.browse`), study loading
from spools and handles, and the trame app driven without a browser."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest

from biomech_sim_core.catalog.browse import trigram_score
from biomech_sim_core.models import FileFormat, GenericMeta, SimulationResultMeta, SolverRef
from biomech_sim_core.workflow import RUN_ID_ENV, ArtifactHandle, WorkflowContext


def test_trigram_score_ranks_verbatim_terms_and_tolerates_typos():
    text = "febio_result_hdf5 mesh_convergence/knee001/h0_5"
    assert trigram_score("h0_5", text) == 1.0
    assert 0.0 < trigram_score("h0_5", "mesh_convergence/knee001/h0_7") < 1.0  # only "h0"
    assert trigram_score("kneemsh", "kneemesh_mesh") > 0.5 > trigram_score("kneemsh", "run_febio")
    assert trigram_score("", text) == 0.0


@pytest.fixture
def study(tmp_path, monkeypatch) -> Path:
    """A study with a segmentation and two runs converting it to an HDF5 result; the
    handle points at the second run's result (the first is superseded)."""
    pytest.importorskip("vtk")
    import importlib.util

    spec = importlib.util.spec_from_file_location("_febio_result_tests", Path(__file__).with_name("test_febio_result.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    write_result = module.write_result

    monkeypatch.delenv(RUN_ID_ENV, raising=False)
    root = tmp_path / "study"
    (root / "config").mkdir(parents=True)
    (root / "config" / "config.yaml").write_text("storage:\n  blob_root: .bms/blobs\n  spool_dir: .bms/spool\n")
    storage = {
        k: str(root / ".bms" / {"blob_root": "blobs", "spool_dir": "spool"}.get(k, k))
        for k in ("spool_dir", "delta_root", "scratch_root", "blob_root")
    }
    ctx = WorkflowContext.from_config({"study": {"slug": "demo", "title": "Demo knee"}, "storage": storage}, "demo_wf", repo=root)
    ctx.register_run({"knee007": {}})
    subject = ctx.subject_id("knee007")
    seg_file = tmp_path / "seg.nrrd"
    seg_file.write_bytes(b"segmentation")
    with ctx.tracker().activity("ingest_segmentation", "ingest", subject_id=subject) as act:
        seg = act.produce(seg_file, name="segmentation", format=FileFormat.OTHER, metadata=GenericMeta(description="labels"))
    ArtifactHandle(activity_id=act.id, artifacts={"seg": seg}).write(root / "handles" / "knee007" / "seg.json")
    for i in (1, 2):
        path = tmp_path / f"r{i}.hdf5"
        write_result(path)
        path.write_bytes(path.read_bytes() + bytes(i))  # distinct blobs
        with ctx.tracker().activity("xplt_to_hdf5", "conversion", subject_id=subject, parameters={"run": i}) as act:
            act.use(seg, "segmentation", materialize=False)
            meta = SimulationResultMeta(solver=SolverRef(name="febio", version="4.13.0"), converged=True)
            res = act.produce(path, name="febio_result_hdf5", format=FileFormat.HDF5, metadata=meta)
    ArtifactHandle(activity_id=act.id, artifacts={"hdf5": res}).write(root / "handles" / "knee007" / "hdf5.json")
    return root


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
    from biomech_sim_core.dashboard.convergence import qoi_rows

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
    out = qoi_rows(pl.DataFrame(rows), ["coarse", "fine"], "coarse")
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
