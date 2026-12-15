"""How workflow runs end, and starting clean after an aborted one (ADR-0019)."""

from __future__ import annotations

import os
import signal
from pathlib import Path

import pytest

from biomech_sim_core import runs
from biomech_sim_core.capture import Tracker
from biomech_sim_core.catalog.browse import Browser, stage_graph
from biomech_sim_core.catalog.standing import DraftCitationError
from biomech_sim_core.dashboard.results import Studies
from biomech_sim_core.maintenance import settle_study
from biomech_sim_core.models import Artifact, FileFormat, GenericMeta, Release, WorkflowRun, run_standing
from biomech_sim_core.models.common import utcnow
from biomech_sim_core.runs import AbortedRunError, OrphanedJobsError, RunJournal, _record_path, journals
from biomech_sim_core.workflow import RUN_ID_ENV, ArtifactHandle, UnpinnedCodeError, WorkflowContext


def text(art: Artifact) -> str:
    assert isinstance(art.metadata, GenericMeta)
    return art.metadata.description


class Study:
    """A study on disk whose "workflow" makes one handle per step, as Snakemake would."""

    def __init__(self, root: Path) -> None:
        self.root = root
        (root / "config").mkdir(parents=True)
        (root / "config" / "config.yaml").write_text(
            "study: {slug: demo, title: t}\nstorage: {blob_root: .b/blobs, spool_dir: .b/spool, delta_root: .b/t, scratch_root: .b/s}\n"
        )

    def ctx(self, workflow: str = "wf", **provenance) -> WorkflowContext:
        storage = {
            k: str(self.root / ".b" / d) for k, d in (("blob_root", "blobs"), ("spool_dir", "spool"), ("delta_root", "t"), ("scratch_root", "s"))
        }
        config = {"study": {"slug": "demo", "title": "t"}, "storage": storage, "provenance": provenance}
        return WorkflowContext.from_config(config, workflow, repo=self.root)

    def start(self, workflow: str = "wf", **provenance) -> WorkflowContext:
        ctx = self.ctx(workflow, **provenance)
        ctx.prepare()
        ctx.register_run({})
        return ctx

    def handle(self, name: str) -> Path:
        return self.root / "handles" / f"{name}.json"

    def metadata(self, name: str) -> Path:
        return _record_path(self.root / ".snakemake" / "metadata", f"handles/{name}.json")

    def step(self, ctx: WorkflowContext, name: str, content: str, uses: str | None = None) -> None:
        self.handle(name).unlink(missing_ok=True)  # Snakemake does this before running a step
        with ctx.tracker().activity(name, "analysis") as act:
            if uses:
                act.use(ArtifactHandle.read(self.handle(uses)).one("out"), "input")
            (act.workdir / "f").write_text(content)
            out = act.produce(act.workdir / "f", name=name, format=FileFormat.OTHER, metadata=GenericMeta(description=content))
        ArtifactHandle(activity_id=act.id, artifacts={"out": out}).write(self.handle(name))
        self.metadata(name).parent.mkdir(parents=True, exist_ok=True)
        self.metadata(name).write_text(content)

    def content(self) -> dict[str, str]:
        """Handle -> what its artifact and Snakemake's record of it say."""
        out = {}
        for p in sorted((self.root / "handles").rglob("*.json")):
            art = ArtifactHandle.read(p).one("out")
            assert self.metadata(p.stem).read_text() == text(art)
            out[p.stem] = text(art)
        return out

    def browser(self) -> Browser:
        return Studies.load([self.root]).browser()

    def outcomes(self) -> list[str]:
        b = self.browser()
        runs = sorted(b.catalog.workflow_runs.values(), key=lambda r: r.started_at)
        return [str(r.outcome) for r in runs]


@pytest.fixture
def s(tmp_path, monkeypatch):
    monkeypatch.delenv(RUN_ID_ENV, raising=False)
    handlers = {n: signal.getsignal(n) for n in (signal.SIGINT, signal.SIGTERM)}
    s = Study(tmp_path / "study")
    ctx = s.start()
    s.step(ctx, "a", "a1")
    s.step(ctx, "b", "b1", uses="a")
    ctx.end_run(success=True)
    yield s
    os.environ.pop(RUN_ID_ENV, None)
    for n, h in handlers.items():
        signal.signal(n, h)


def die(ctx: WorkflowContext) -> None:
    """SIGKILL: the lock is gone, nothing else happens."""
    assert ctx._journal is not None
    ctx._journal.release()
    del os.environ[RUN_ID_ENV]


def interrupt(ctx: WorkflowContext) -> None:
    with pytest.raises(KeyboardInterrupt):
        signal.raise_signal(signal.SIGINT)
    ctx.end_run(success=False)


def test_completed_and_failed_runs_keep_their_results(s):
    assert s.outcomes() == ["completed"] and not list(journals(s.root))
    ctx = s.start()
    s.step(ctx, "a", "a2")
    ctx.end_run(success=False)  # a later step failed by itself
    assert s.content() == {"a": "a2", "b": "b1"} and s.outcomes() == ["completed", "failed"]
    assert not list(journals(s.root)) and RUN_ID_ENV not in os.environ
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler


def test_an_interrupted_run_puts_back_the_results_before_it(s):
    mtime = s.handle("a").stat().st_mtime_ns
    ctx = s.start()
    s.step(ctx, "a", "a2")
    s.step(ctx, "c", "c2", uses="a")
    s.handle("b").unlink()  # its step was running
    interrupt(ctx)
    assert s.content() == {"a": "a1", "b": "b1"} and s.handle("a").stat().st_mtime_ns == mtime
    assert not s.metadata("c").exists()
    b = s.browser()
    assert s.outcomes() == ["completed", "aborted"]
    made = {text(a): b.outcome(b.generated_by(a)) for a in b.catalog.artifacts.values()}
    assert made == {"a1": "completed", "b1": "completed", "a2": "aborted", "c2": "aborted"}  # also steps that had finished
    [study_id] = b.catalog.studies
    assert {r.activity.name for r in b.runs(study_id) if r.state == "aborted"} == {"a", "c"}
    assert set(stage_graph(b, study_id, history=False).nodes) == {"a", "b"}
    assert set(stage_graph(b, study_id).nodes) == {"a", "b", "c"}

    s.start().end_run(success=True)  # the next run starts clean, and the aborted one can no longer be resumed
    assert s.content() == {"a": "a1", "b": "b1"} and not list(journals(s.root))


def test_a_killed_run_is_settled_by_the_next_one(s):
    ctx = s.start()
    s.step(ctx, "a", "a2")
    assert s.browser().running
    die(ctx)
    b = s.browser()  # before anything settles it
    assert not b.running and {text(b.catalog.artifacts[i]) for i in b.current} == {"a1", "b1"}
    assert s.content()["a"] == "a2"
    s.ctx().prepare()
    assert s.content() == {"a": "a1", "b": "b1"} and s.outcomes() == ["completed", "aborted"]
    s.ctx().prepare()  # once is enough
    assert len(list((s.root / ".b/spool").glob("*workflow_run_end*"))) == 2


def test_resuming_is_explicit_and_gives_a_draft(s):
    ctx = s.start()
    s.step(ctx, "a", "a2")
    interrupt(ctx)
    s.ctx(resume_aborted=True).prepare()  # e.g. a dry run
    assert s.content() == {"a": "a2", "b": "b1"}
    s.ctx().prepare()  # not resuming after all
    assert s.content() == {"a": "a1", "b": "b1"}
    ctx = s.start(resume_aborted=True)
    s.step(ctx, "b", "b2", uses="a")
    ctx.end_run(success=True)
    assert s.content() == {"a": "a2", "b": "b2"}
    b = s.browser()
    last = max(b.catalog.workflow_runs.values(), key=lambda r: r.started_at)
    assert any("resumes aborted run" in r for r in last.draft_reasons or [])
    [b2] = [a for a in b.catalog.artifacts.values() if a.name == "b" and a.id in b.current]
    assert [a.name for a in b.aborted_upstream(b2)] == ["a"]
    with pytest.raises(UnpinnedCodeError):
        s.ctx(resume_aborted=True, require_clean_tree=True).prepare()


def test_other_workflows_and_living_runs_are_left_alone(s):
    main, other = s.start(), None
    s.step(main, "a", "a2")
    del os.environ[RUN_ID_ENV]
    other = s.start("sub")  # while main runs
    s.step(other, "d", "d1")
    die(other)
    s.ctx().prepare()
    assert s.content() == {"a": "a2", "b": "b1"}  # only the dead one's handle is gone
    assert [j.read().state for j in journals(s.root)].count("running") == 1


def test_resuming_does_not_overwrite_newer_results(s):
    sub = s.start("sub")
    s.step(sub, "a", "a2")
    s.step(sub, "d", "d1")
    interrupt(sub)
    main = s.start()
    s.step(main, "a", "a3")
    main.end_run(success=True)
    s.ctx("sub", resume_aborted=True).prepare()
    assert s.content() == {"a": "a3", "b": "b1", "d": "d1"}


def test_a_job_that_outlives_its_run_cannot_write_handles(s):
    ctx = s.start()
    assert ctx._journal is not None
    run_id = os.environ[RUN_ID_ENV]
    die(ctx)
    s.ctx().prepare()
    os.environ[RUN_ID_ENV] = run_id  # the surviving job
    with pytest.raises(AbortedRunError):
        s.step(ctx, "c", "late")
    assert set(s.content()) == {"a", "b"}


def test_the_next_run_waits_for_steps_that_outlive_a_killed_one(s):
    ctx = s.start()
    s.ctx().prepare()  # in a job: the run's id and journal are in the environment
    s.step(ctx, "a", "a2")
    die(ctx)
    with pytest.raises(OrphanedJobsError):
        s.ctx().prepare()
    assert s.content()["a"] == "a2"
    runs._held.pop().close()  # the job ends
    s.ctx().prepare()
    assert s.content() == {"a": "a1", "b": "b1"}


def test_settle_asks_before_judging_another_machine(s, capsys):
    ctx = s.start()
    s.step(ctx, "a", "a2")
    die(ctx)
    [journal] = journals(s.root)
    journal.update(host="cluster-login1")
    s.ctx().prepare()
    assert s.content()["a"] == "a2" and "has not ended" in capsys.readouterr().out
    settle_study(s.root, force=False)
    assert "cannot tell" in capsys.readouterr().out and s.content()["a"] == "a2"
    settle_study(s.root, force=True)
    assert s.content()["a"] == "a1" and s.outcomes() == ["completed", "aborted"]


def test_settling_can_be_interrupted(s, monkeypatch):
    ctx = s.start()
    s.step(ctx, "a", "a2")
    s.step(ctx, "c", "c2")
    die(ctx)
    [journal] = journals(s.root)
    put = RunJournal._put
    monkeypatch.setattr(RunJournal, "_put", lambda self, state, name, side: put(self, state, name, side) if name == "a.json" else 1 / 0)
    with pytest.raises(ZeroDivisionError):
        journal.settle()
    monkeypatch.setattr(RunJournal, "_put", put)
    s.ctx().prepare()
    assert s.content() == {"a": "a1", "b": "b1"}
    s.ctx(resume_aborted=True).prepare()
    assert s.content() == {"a": "a2", "b": "b1", "c": "c2"}


def test_snakefiles_without_prepare_are_unchanged(s):
    ctx = s.ctx()  # generated before ADR-0019
    ctx.register_run({})
    assert not list(journals(s.root)) and s.browser().outcome(None) == "not recorded"
    assert s.outcomes() == ["completed", "None"]


def test_nothing_built_on_an_aborted_run_can_be_released(world, tmp_path):
    cat, study = world["catalog"], world["study"]

    def produce(outcome: str | None, name: str, inputs=()):
        run = WorkflowRun(study_id=study.id, engine="snakemake", workflow_name="w", draft_reasons=[], records_outcome=True)
        cat.add_workflow_run(run)
        tracker = Tracker(cat, world["store"], study.id, environment=world["tracker"].environment, scratch_root=tmp_path, workflow_run_id=run.id)
        with tracker.activity(name, "analysis") as act:
            for a in inputs:
                act.use(a, "input", materialize=False)
            (act.workdir / "f").write_text(name)
            art = act.produce(act.workdir / "f", name=name, format=FileFormat.OTHER, metadata=GenericMeta(description=name))
        if outcome:
            cat.end_workflow_run(run.id, outcome, utcnow())
        return art, cat.workflow_runs[run.id]

    good, good_run = produce("completed", "good")
    bad, bad_run = produce("aborted", "bad")
    open_, open_run = produce(None, "open")
    built, _ = produce("completed", "built", [bad])
    assert run_standing(good_run) == ("record", [])
    assert run_standing(bad_run) == ("draft", ["aborted run"]) and run_standing(open_run) == ("draft", ["the run has not finished"])
    cat.end_workflow_run(bad_run.id, "completed", utcnow())  # the first ending stands
    assert cat.workflow_runs[bad_run.id].outcome == "aborted"
    cat.add_release(Release(study_id=study.id, name="ok", artifact_ids=frozenset({good.id})))
    for art in (bad, open_, built):
        with pytest.raises(DraftCitationError):
            cat.add_release(Release(study_id=study.id, name="no", artifact_ids=frozenset({art.id}), pin_upstream=False))
