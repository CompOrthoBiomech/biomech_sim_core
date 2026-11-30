"""Study maintenance: discard superseded artifacts and garbage-collect their blobs.

    python -m biomech_sim_core.maintenance gc <study root> [--superseded] [--grace 1h] [--execute]

Without `--execute` this is a dry run that only reports. Two steps:

1. `--superseded`: tombstone every artifact that the study's handles do not need,
   i.e. not a current artifact (pointed to by a handle) and not upstream of one,
   for example the outputs of troubleshooting re-runs. Each tombstone is a spool
   record (`TombstoneRecord`), so the decision is kept with the rest of the
   provenance and replays into any catalog. Records and lineage stay.
2. GC (`biomech_sim_core.gc`): evict blobs that no live (non-tombstoned) artifact
   references and that are older than `--grace`. A blob shared with a live artifact
   (identical bytes) is kept.

Refuses to run while Snakemake holds a lock in the study (a workflow is running, so
handles may be about to change and new blobs may not be recorded yet).
"""

from __future__ import annotations

import argparse
import re
from collections import Counter
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from .catalog.memory import InMemoryCatalog


def superseded_artifacts(catalog: InMemoryCatalog, current: set[UUID]) -> set[UUID]:
    """Live artifacts that are neither current nor upstream of a current one."""
    if not current:
        raise ValueError("no current artifacts (no handles?): refusing to treat every artifact as superseded")
    keep = set(current)
    for a in current:
        if a in catalog.artifacts:
            keep |= catalog.upstream(a)
    return {a for a in catalog.artifacts if a not in keep and a not in catalog.tombstoned}


def parse_duration(text: str) -> timedelta:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smhd])", text.strip())
    if not m:
        raise argparse.ArgumentTypeError(f"duration like 30m, 1h, 7d: {text!r}")
    unit = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}[m[2]]
    return timedelta(**{unit: float(m[1])})


def _locked(study_root: Path) -> bool:
    locks = study_root / ".snakemake" / "locks"
    return locks.is_dir() and any(locks.iterdir())


def gc_study(study_root: Path, superseded: bool, grace: timedelta, execute: bool, reason: str) -> None:
    from .catalog.spool import SpoolCatalog
    from .dashboard.results import Studies, _config, _path
    from .gc import execute_gc, plan_gc

    if _locked(study_root):
        raise SystemExit(f"{study_root}: Snakemake holds a lock (a workflow is running); try again when it is done")
    studies = Studies.load([study_root])
    catalog = studies.catalog
    [store] = set(studies.stores.values()) or {None}
    if store is None:
        raise SystemExit(f"{study_root}: no study records in the spool")
    size = {d: store.local_path(d).stat().st_size for d, _ in store.iter_digests()}

    if superseded:
        ids = superseded_artifacts(catalog, set(studies.current))
        by_name = Counter(catalog.artifacts[i].name for i in ids)
        print(f"{len(ids)} superseded artifacts to tombstone ({', '.join(f'{n} x{k}' for n, k in by_name.most_common())})")
        spool = SpoolCatalog(_path(study_root, str(_config(study_root)["storage"]["spool_dir"]))) if execute else None
        for i in sorted(ids, key=lambda i: catalog.artifacts[i].created_at):
            if spool is not None:
                spool.tombstone(i, reason)
            catalog.tombstone(i, reason)  # in memory: so the GC plan below sees it, even in a dry run

    plan = plan_gc(catalog, store, grace=grace)
    total = sum(size.get(d, 0) for d in plan.digests)
    print(f"GC: {len(plan.digests)} of {plan.n_blobs_in_store} blobs, {total / 1e9:.2f} GB, older than {grace}")
    if not execute:
        print("dry run: nothing changed (add --execute)")
        return
    deleted = execute_gc(plan, catalog, store)
    print(f"evicted {len(deleted)} blobs, {sum(size.get(d, 0) for d in deleted) / 1e9:.2f} GB")


def main() -> None:
    parser = argparse.ArgumentParser(description="Discard superseded artifacts and garbage-collect their blobs.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gc", help="tombstone superseded artifacts and/or garbage-collect blobs")
    g.add_argument("study", type=Path, help="study root (config/config.yaml, handles/)")
    g.add_argument("--superseded", action="store_true", help="first tombstone artifacts the handles do not need")
    g.add_argument("--grace", type=parse_duration, default=timedelta(days=7), help="only blobs older than this (default 7d)")
    g.add_argument("--reason", default="superseded by later runs (not needed by the current handles)")
    g.add_argument("--execute", action="store_true", help="really tombstone and delete (default: dry run)")
    args = parser.parse_args()
    gc_study(args.study.resolve(), args.superseded, args.grace, args.execute, args.reason)


if __name__ == "__main__":
    main()
