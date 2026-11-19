"""Garbage collection designed to be boring and safe.

Two-phase: `plan_gc()` is a pure, read-only dry run that returns a GcPlan you
can inspect/save. `execute_gc(plan)` deletes ONLY what's in the plan, and
re-checks each blob is still unreferenced immediately before deleting it.

A blob is collectable iff ALL of:
  1. no live (non-tombstoned) artifact references its digest,
  2. no pinned artifact (release member, or upstream of one) references it,
  3. it was written more than `grace` ago (protects in-flight activities whose
     blobs are uploaded but whose catalog transaction hasn't committed yet).

Catalog rows are never deleted by GC, so lineage stays intact even when bytes
are evicted. (Postgres impl: set blob.state='evicted' + write an audit_event.)
"""

from __future__ import annotations

from datetime import datetime, timedelta

from pydantic import Field

from .catalog.base import Catalog
from .models.common import BioSimModel, utcnow
from .storage.base import BlobStore


class GcPlan(BioSimModel):
    created_at: datetime = Field(default_factory=utcnow)
    grace: timedelta
    digests: tuple[str, ...]
    n_blobs_in_store: int


def _protected_digests(catalog: Catalog) -> set[str]:
    protected = set(catalog.live_digests())
    for aid in catalog.pinned_artifact_ids():
        protected.add(catalog.get_artifact(aid).digest)
    return protected


def plan_gc(catalog: Catalog, store: BlobStore, grace: timedelta = timedelta(days=7)) -> GcPlan:
    protected = _protected_digests(catalog)
    cutoff = utcnow() - grace
    stored = list(store.iter_digests())
    candidates = tuple(
        sorted(d for d, written in stored if d not in protected and written < cutoff)
    )
    return GcPlan(grace=grace, digests=candidates, n_blobs_in_store=len(stored))


def execute_gc(plan: GcPlan, catalog: Catalog, store: BlobStore) -> list[str]:
    """Delete planned blobs that are *still* unprotected. Returns deleted digests."""
    protected = _protected_digests(catalog)
    deleted = []
    for d in plan.digests:
        if d in protected:
            continue  # became referenced since planning - skip
        store.delete(d)
        deleted.append(d)
    return deleted
