"""Draft and record runs (ADR-0015): which artifacts may be cited.

An artifact is *record* if the activity that made it belongs to a record workflow
run (clean, pinned code; not exploratory), or if it is primary data (ingested
without a generating activity: nothing was computed); otherwise it is a *draft*. Releases and
V&V40 credibility evidence may cite record artifacts only, and with
`upstream=True` (releases that pin their upstream) everything they were made from
must be record too: a clean result built on a draft segmentation is still a draft.
A draft becomes citable by re-running from a clean commit, not by relabelling.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal
from uuid import UUID

from ..models import run_standing
from .memory import InMemoryCatalog


class DraftCitationError(ValueError):
    """A release or evidence would cite draft artifacts."""


def artifact_standing(catalog: InMemoryCatalog, artifact_id: UUID) -> tuple[Literal["record", "draft"], list[str]]:
    art = catalog.artifacts[artifact_id]
    if art.generated_by is None:
        return "record", []  # primary data: nothing was computed, so no code state to judge
    act = catalog.activities.get(art.generated_by)
    if act is None:
        return "draft", ["its generating activity is not in the catalog"]
    run = catalog.workflow_runs.get(act.workflow_run_id) if act.workflow_run_id else None
    return run_standing(run)


def check_citable(catalog: InMemoryCatalog, artifact_ids: Iterable[UUID], upstream: bool = True) -> None:
    """Raise DraftCitationError naming every draft among `artifact_ids` (and, with
    `upstream`, among what they were made from)."""
    ids = set(artifact_ids)
    if upstream:
        for a in list(ids):
            ids |= catalog.upstream(a)
    drafts = []
    for a in sorted(ids, key=str):
        standing, reasons = artifact_standing(catalog, a)
        if standing == "draft":
            drafts.append(f"{catalog.artifacts[a].name} ({a}): {'; '.join(reasons)}")
    if drafts:
        raise DraftCitationError(
            f"{len(drafts)} draft artifact(s) cannot be cited; re-run them from a clean commit (ADR-0015):\n  " + "\n  ".join(drafts)
        )
