"""Dashboard (ADR-0014): catalog search/tree/lineage (`catalog.browse`), study loading
from spools and handles, and the trame app driven without a browser."""

from __future__ import annotations

from pathlib import Path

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
    dash = Dashboard(Studies.load([study]), server)
    s = server.state
    s.query = "febio_result_hdf5"
    dash.refresh()
    hit = s.hits[0]
    dash.reveal(hit["node"])
    assert s.viewable and s.detail["current"] and dash.panel.get("loaded")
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

    dash.reveal(s.upstream[0]["node"])  # follow lineage to the segmentation: not viewable
    assert not s.viewable and s.detail["title"] == "segmentation" and not dash.panel.get("loaded")
