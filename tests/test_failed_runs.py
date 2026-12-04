"""Failed runs keep their logs (and subject), and the browser lists runs by state."""

from __future__ import annotations

from uuid import uuid4

import pytest

from biomech_sim_core.capture import Tracker
from biomech_sim_core.catalog import InMemoryCatalog
from biomech_sim_core.catalog.browse import Browser, stage_graph
from biomech_sim_core.models import FileFormat, GenericMeta, LogMeta, Study, Subject
from biomech_sim_core.storage import LocalBlobStore


def test_a_failed_run_keeps_its_log_and_subject_and_drops_partial_results(tmp_path):
    cat, store = InMemoryCatalog(), LocalBlobStore(tmp_path / "blobs")
    study = Study(slug="s", title="t")
    cat.add_study(study)
    subject = Subject(study_id=study.id, pseudonym="knee042")
    cat.add_subject(subject)
    tracker = Tracker(cat, store, study.id, scratch_root=tmp_path / "scratch")

    with tracker.activity("run_febio", "simulation", subject_id=subject.id) as act:
        (act.workdir / "run.log").write_text("ok")
        (act.workdir / "run.xplt").write_bytes(b"result")
        act.produce(act.workdir / "run.log", name="febio_log", format=FileFormat.TEXT, metadata=LogMeta(stream="solver"))
        good = act.produce(act.workdir / "run.xplt", name="febio_result", format=FileFormat.OTHER, metadata=GenericMeta(description="x"))
    with pytest.raises(RuntimeError), tracker.activity("run_febio", "simulation", subject_id=subject.id) as act:
        (act.workdir / "run.log").write_text("ERROR: negative jacobian")
        (act.workdir / "partial.xplt").write_bytes(b"partial")
        act.produce(act.workdir / "run.log", name="febio_log", format=FileFormat.TEXT, metadata=LogMeta(stream="solver"))
        act.produce(act.workdir / "partial.xplt", name="febio_result", format=FileFormat.OTHER, metadata=GenericMeta(description="x"))
        raise RuntimeError("FEBio produced no plot file (exit 1); see log")

    [failed] = [a for a in cat.activities.values() if a.status.value == "failed"]
    assert failed.subject_id == subject.id and "see log" in (failed.error or "")
    outputs = [a for a in cat.artifacts.values() if a.generated_by == failed.id]
    assert [a.name for a in outputs] == ["febio_log"]  # the log is kept, the partial result is not
    assert store.local_path(outputs[0].digest).read_text() == "ERROR: negative jacobian"

    b = Browser(cat, current={good.id: "knee042"})
    runs = b.runs(study.id, stage="run_febio")
    assert [(r.state, r.subject, [a.name for a in r.outputs]) for r in runs] == [
        ("failed", "knee042", ["febio_log"]),
        ("current", "knee042", ["febio_log", "febio_result"]),
    ]
    assert b.runs(study.id, subject="other") == []
    node = stage_graph(b, study.id).nodes["run_febio"]
    assert (node.runs, node.current, node.failed) == (2, 1, 1)


def test_dashboard_lists_runs_and_failed_only(study):
    pytest.importorskip("trame")
    root = study

    from biomech_sim_core.dashboard.app import Dashboard
    from biomech_sim_core.dashboard.results import Studies
    from biomech_sim_core.dashboard.viewer import make_server
    from biomech_sim_core.workflow import WorkflowContext

    # a failed run of a stage that has no artifacts (so no tree node)
    storage = {
        k: str(root / ".bms" / {"blob_root": "blobs", "spool_dir": "spool"}.get(k, k))
        for k in ("spool_dir", "delta_root", "scratch_root", "blob_root")
    }
    ctx = WorkflowContext.from_config({"study": {"slug": "demo", "title": "Demo knee"}, "storage": storage}, "demo_wf", repo=root)
    with pytest.raises(ValueError), ctx.tracker().activity("extract_qois", "postprocess", subject_id=ctx.subject_id("knee007")):
        raise ValueError("no stress in result")

    dash = Dashboard(Studies.load([root]), make_server(f"runs_{uuid4().hex[:6]}"))
    s = dash.state
    workflow = next(n for n in dash._nodes.values() if n.kind == "workflow")
    dash.reveal(workflow.id)
    assert s.main == "graph" and s.runs_n == 4 and s.runs_failed_n == 1  # ingest, 2 conversions, 1 failed
    s.runs_failed_only = True
    dash._list_runs()
    [run] = s.runs
    assert run["state"] == "failed" and "no stress" in run["error"] and "knee007" in run["subtitle"]
    dash.pick_stage("extract_qois")  # not in the tree: still shows its runs
    assert s.detail["title"] == "extract_qois" and s.runs_n == 1
    assert 'data-stage="extract_qois"' not in s.graph_svg  # no current result depends on it
    s.graph_history = True
    assert dash._scope is not None
    dash._show_scope(dash._scope)
    assert 'data-stage="extract_qois"' in s.graph_svg
