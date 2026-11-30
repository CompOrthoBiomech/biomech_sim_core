"""Draft and record runs (ADR-0015)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from biomech_sim_core.capture import Tracker
from biomech_sim_core.catalog.browse import Browser
from biomech_sim_core.catalog.standing import DraftCitationError, artifact_standing
from biomech_sim_core.maintenance import superseded_artifacts
from biomech_sim_core.models import FileFormat, GenericMeta, Release, WorkflowRun, run_standing
from biomech_sim_core.models.provenance import GitState
from biomech_sim_core.workflow import draft_reasons_for

CLEAN = GitState(commit="abc", dirty=False)


def test_draft_reasons_are_decided_from_the_code_state_and_purpose():
    assert draft_reasons_for(CLEAN, None, "production") == []
    assert draft_reasons_for(GitState(commit="abc", dirty=True), None, "verification") == ["uncommitted changes"]
    assert draft_reasons_for(None, "file:///src/core", "exploratory") == [
        "not a git checkout",
        "biomech_sim_core from a local directory (file:///src/core)",
        "exploratory run",
    ]


def test_run_standing_treats_older_records_as_drafts(world):
    study_id = world["study"].id
    legacy = WorkflowRun(study_id=study_id, engine="snakemake", workflow_name="w", workflow_version="abc-dirty")
    assert run_standing(legacy) == ("draft", ["recorded before draft/record runs (ADR-0015)", "uncommitted changes"])
    assert run_standing(None)[0] == "draft"
    assert run_standing(WorkflowRun(study_id=study_id, engine="python", workflow_name="w", draft_reasons=[])) == ("record", [])


def _produce(tracker: Tracker, name: str, path, inputs=()):
    with tracker.activity(name, "analysis") as act:
        for a in inputs:
            act.use(a, "input", materialize=False)
        path.write_bytes(name.encode())
        return act.produce(path, name=name, format=FileFormat.OTHER, metadata=GenericMeta(description=name))


def test_releases_refuse_drafts_and_their_downstream(world, tmp_path):
    cat, store, study = world["catalog"], world["store"], world["study"]
    record = world["tracker"]  # the fixture's run is a record run
    draft_run = WorkflowRun(study_id=study.id, engine="python", workflow_name="w", draft_reasons=["uncommitted changes"])
    cat.add_workflow_run(draft_run)
    draft = Tracker(cat, store, study.id, environment=record.environment, scratch_root=tmp_path, workflow_run_id=draft_run.id)

    clean = _produce(record, "clean", tmp_path / "a", [world["ct"]])
    tried = _produce(draft, "tried", tmp_path / "b", [world["ct"]])
    built_on_draft = _produce(record, "built_on_draft", tmp_path / "c", [tried])
    assert artifact_standing(cat, world["ct"].id) == ("record", [])  # primary data
    assert artifact_standing(cat, tried.id) == ("draft", ["uncommitted changes"])

    cat.add_release(Release(study_id=study.id, name="ok", artifact_ids=frozenset({clean.id})))
    with pytest.raises(DraftCitationError, match="tried"):
        cat.add_release(Release(study_id=study.id, name="bad", artifact_ids=frozenset({tried.id})))
    with pytest.raises(DraftCitationError, match="tried"):  # record itself, but made from a draft
        cat.add_release(Release(study_id=study.id, name="bad2", artifact_ids=frozenset({built_on_draft.id})))
    cat.add_release(Release(study_id=study.id, name="shallow", artifact_ids=frozenset({built_on_draft.id}), pin_upstream=False))

    b = Browser(cat, current={clean.id: "s0001"})
    titles = {n.title.split(" [")[0] for root in b.tree(superseded=True, record_only=True) for n, _ in root.walk() if n.artifact}
    assert "tried" not in titles and {"clean", "built_on_draft"} <= titles
    assert {r.activity.name: r.standing for r in b.runs(study.id)} == {"clean": "record", "tried": "draft", "built_on_draft": "record"}

    # retention: only drafts, never what a release pins
    assert superseded_artifacts(cat, {clean.id}, drafts_only=True) == set()  # "tried" is upstream of a release
    assert superseded_artifacts(cat, {clean.id}, older_than=timedelta(days=1)) == set()  # all too new


def test_register_run_records_purpose_and_draft_reasons(study):
    from biomech_sim_core.dashboard.results import Studies

    [run] = Studies.load([study]).catalog.workflow_runs.values()
    assert run.purpose == "production" and "not a git checkout" in (run.draft_reasons or [])
    assert run_standing(run)[0] == "draft"
