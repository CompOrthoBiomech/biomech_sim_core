"""Study maintenance: discard superseded artifacts and garbage-collect their blobs.

    python -m biomech_sim_core.maintenance gc <study root> [--superseded] [--grace 1h] [--execute]

Without `--execute` this is a dry run that only reports. Two steps:

1. `--superseded`: tombstone every artifact that the study's handles do not need,
   i.e. not a current artifact (pointed to by a handle) and not upstream of one,
   for example the outputs of troubleshooting re-runs, and not pinned by a release.
   `--drafts-only --older-than 14d` makes it a retention policy for draft runs
   (ADR-0015): record runs' outputs stay. Each tombstone is a spool
   record (`TombstoneRecord`), so the decision is kept with the rest of the
   provenance and replays into any catalog. Records and lineage stay.
2. GC (`biomech_sim_core.gc`): evict blobs that no live (non-tombstoned) artifact
   references and that are older than `--grace`. A blob shared with a live artifact
   (identical bytes) is kept.

`--superseded --execute` also gives up the option to resume aborted runs (ADR-0019), as it
discards what they made.

    python -m biomech_sim_core.maintenance settle <study root> [--force]

marks runs that died without an ending as aborted and puts back the results from before
them. The next run does this by itself; `--force` is for a run that died on another
machine, where this one cannot tell.

    python -m biomech_sim_core.maintenance discard-sources <study root> <folder> [--allow-drafts] [--execute]

deletes local copies of archived sources that a succeeded ingest has fully taken in
(ADR-0022): each file's SHA-256 must be recorded by the ingest (`sources` of
`ingest_masks`, the members of a kept archive), the ingest's outputs must be live with
their blobs present, and it must be from a record run (`--allow-drafts` also accepts
drafts). Other files are listed and left. Dry run without `--execute`.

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


def superseded_artifacts(catalog: InMemoryCatalog, current: set[UUID], drafts_only: bool = False, older_than: timedelta | None = None) -> set[UUID]:
    """Live artifacts that are neither current, nor upstream of a current one, nor
    pinned by a release. `drafts_only`: only outputs of draft runs (ADR-0015);
    `older_than`: only artifacts created at least that long ago (a retention policy:
    e.g. drafts older than 14 days)."""
    from .catalog.standing import artifact_standing
    from .models.common import utcnow

    if not current:
        raise ValueError("no current artifacts (no handles?): refusing to treat every artifact as superseded")
    keep = set(current) | catalog.pinned_artifact_ids()
    for a in list(keep):
        if a in catalog.artifacts:
            keep |= catalog.upstream(a)
    cutoff = None if older_than is None else utcnow() - older_than
    return {
        a
        for a, art in catalog.artifacts.items()
        if a not in keep
        and a not in catalog.tombstoned
        and (cutoff is None or art.created_at < cutoff)
        and (not drafts_only or artifact_standing(catalog, a)[0] == "draft")
    }


def parse_duration(text: str) -> timedelta:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smhd])", text.strip())
    if not m:
        raise argparse.ArgumentTypeError(f"duration like 30m, 1h, 7d: {text!r}")
    unit = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}[m[2]]
    return timedelta(**{unit: float(m[1])})


def _locked(study_root: Path) -> bool:
    locks = study_root / ".snakemake" / "locks"
    return locks.is_dir() and any(locks.iterdir())


def gc_study(
    study_root: Path,
    superseded: bool,
    grace: timedelta,
    execute: bool,
    reason: str,
    drafts_only: bool = False,
    older_than: timedelta | None = None,
) -> None:
    from .catalog.spool import SpoolCatalog
    from .dashboard.results import Studies, _config, _path
    from .gc import execute_gc, plan_gc
    from .runs import journals

    if _locked(study_root):
        raise SystemExit(f"{study_root}: Snakemake holds a lock (a workflow is running); try again when it is done")
    if execute and superseded:
        for journal in journals(study_root):
            if journal.read().state == "aborted":
                journal.arrange("before")
                journal.delete()
    studies = Studies.load([study_root])
    if studies.running:
        raise SystemExit(f"{study_root}: workflow run(s) {', '.join(map(str, studies.running))} have not ended (see `settle`)")
    catalog = studies.catalog
    [store] = set(studies.stores.values()) or {None}
    if store is None:
        raise SystemExit(f"{study_root}: no study records in the spool")
    size = {d: store.local_path(d).stat().st_size for d, _ in store.iter_digests()}

    if superseded:
        ids = superseded_artifacts(catalog, set(studies.current), drafts_only, older_than)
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


def settle_study(study_root: Path, force: bool) -> None:
    from .dashboard.results import _config
    from .runs import journals
    from .workflow import WorkflowContext

    config = _config(study_root)
    config["storage"] = {k: str(v if Path(str(v)).is_absolute() or str(v)[:1] in "~$" else study_root / v) for k, v in config["storage"].items()}
    ctx = WorkflowContext.from_config(config, "maintenance", repo=study_root)
    found = False
    for journal in journals(study_root):
        state = journal.read()
        if state.state != "running":
            continue
        found = True
        alive = journal.alive()
        if alive or (alive is None and not force):
            print(
                f"{state.run_id} ({state.workflow_name}) on {state.host}: " + ("running" if alive else "cannot tell from here; --force if it is dead")
            )
        elif journal.jobs_alive() and not force:
            print(f"{state.run_id} ({state.workflow_name}): killed, but steps it started are still running; wait for them or stop them")
        else:
            ctx.settle(journal, "no ending was recorded (killed, crashed or power lost)")
    if not found:
        print("no run without an ending")


def _sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def ingested_digests(catalog: InMemoryCatalog, store, allow_drafts: bool = False) -> dict[str, str]:
    """{SHA-256: where it is kept} of source files a succeeded ingest took in fully:
    `sources` recorded by the activity, or members of a kept archive (`GenericMeta`
    extra "members"). Only if every output of that activity is live with its blob
    present, and (unless `allow_drafts`) the activity's run is a record run."""
    from .catalog.standing import artifact_standing
    from .models import ActivityStatus, GenericMeta

    outputs: dict[UUID, list] = {}
    for art in catalog.artifacts.values():
        if art.generated_by is not None:
            outputs.setdefault(art.generated_by, []).append(art)
    kept: dict[str, str] = {}
    for act in catalog.activities.values():
        arts = outputs.get(act.id, [])
        if act.status is not ActivityStatus.SUCCEEDED or act.activity_type != "ingest" or not arts:
            continue
        if any(a.id in catalog.tombstoned or not store.exists(a.digest) for a in arts):
            continue
        if not allow_drafts and any(artifact_standing(catalog, a.id)[0] != "record" for a in arts):
            continue
        sources = act.parameters.get("sources")
        if isinstance(sources, dict):
            for name, digest in sources.items():
                kept[str(digest)] = f"{act.name}: {name}"
        for a in arts:
            members = a.metadata.extra.get("members") if isinstance(a.metadata, GenericMeta) else None
            if isinstance(members, dict):
                for name, digest in members.items():
                    kept[str(digest)] = f"{a.name}: {name}"
    return kept


def discard_sources(study_root: Path, folder: Path, allow_drafts: bool, execute: bool) -> None:
    from .dashboard.results import Studies

    if _locked(study_root):
        raise SystemExit(f"{study_root}: Snakemake holds a lock (a workflow is running); try again when it is done")
    studies = Studies.load([study_root])
    [store] = set(studies.stores.values()) or {None}
    if store is None:
        raise SystemExit(f"{study_root}: no study records in the spool")
    kept = ingested_digests(studies.catalog, store, allow_drafts)
    files = sorted(p for p in folder.rglob("*") if p.is_file())
    delete, leave = [], []
    for p in files:
        (delete if _sha256(p) in kept else leave).append(p)
    size = sum(p.stat().st_size for p in delete)
    print(f"{folder}: {len(delete)} of {len(files)} files are held by ingested artifacts ({size / 1e9:.2f} GB)")
    for p in leave:
        print(f"  not ingested, left: {p.relative_to(folder)}")
    if not execute:
        print("dry run: nothing deleted (add --execute)")
        return
    for p in delete:
        p.unlink()
    for d in sorted((d for d in folder.rglob("*") if d.is_dir()), key=lambda d: len(d.parts), reverse=True):
        if not any(d.iterdir()):
            d.rmdir()
    if folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()
    print(f"deleted {len(delete)} files, {size / 1e9:.2f} GB")


def main() -> None:
    parser = argparse.ArgumentParser(description="Discard superseded artifacts and garbage-collect their blobs.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gc", help="tombstone superseded artifacts and/or garbage-collect blobs")
    g.add_argument("study", type=Path, help="study root (config/config.yaml, handles/)")
    g.add_argument("--superseded", action="store_true", help="first tombstone artifacts the handles do not need")
    g.add_argument("--grace", type=parse_duration, default=timedelta(days=7), help="only blobs older than this (default 7d)")
    g.add_argument("--drafts-only", action="store_true", help="only outputs of draft runs (ADR-0015); record runs stay")
    g.add_argument("--older-than", type=parse_duration, default=None, help="only artifacts at least this old, e.g. 14d")
    g.add_argument("--reason", default="superseded by later runs (not needed by the current handles)")
    g.add_argument("--execute", action="store_true", help="really tombstone and delete (default: dry run)")
    s = sub.add_parser("settle", help="mark runs that died as aborted and put back the results from before them")
    s.add_argument("study", type=Path, help="study root (config/config.yaml, handles/)")
    s.add_argument("--force", action="store_true", help="also runs started on another machine: only if you know they are dead")
    d = sub.add_parser("discard-sources", help="delete local copies of archived sources that an ingest has taken in (ADR-0022)")
    d.add_argument("study", type=Path, help="study root (config/config.yaml, handles/)")
    d.add_argument("folder", type=Path, help="folder of raw source files (searched recursively)")
    d.add_argument("--allow-drafts", action="store_true", help="also accept ingests from draft runs")
    d.add_argument("--execute", action="store_true", help="really delete (default: dry run)")
    args = parser.parse_args()
    if args.cmd == "discard-sources":
        discard_sources(args.study.resolve(), args.folder.resolve(), args.allow_drafts, args.execute)
        return
    if args.cmd == "settle":
        settle_study(args.study.resolve(), args.force)
        return
    gc_study(args.study.resolve(), args.superseded, args.grace, args.execute, args.reason, args.drafts_only, args.older_than)


if __name__ == "__main__":
    main()
