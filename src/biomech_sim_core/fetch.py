"""Export artifacts from the blob store to ordinary, named files.

Blobs are stored by content hash with no name or extension. A step's handle file
(`handles/<subject>/<step>.json`) records which artifacts it produced; this pulls
them out under readable names, e.g. to open an .xplt in FEBio Studio:

    uv run python -m biomech_sim_core.fetch handles/demo001/run.json xplt -o results/

Once the Postgres catalog exists, lookup by study/subject/name will join this.
"""

from __future__ import annotations

import argparse
import shutil
import tempfile
from collections.abc import Sequence
from pathlib import Path

from .config import Settings
from .models import Artifact
from .storage.base import BlobStore
from .storage.local import LocalBlobStore
from .workflow import ArtifactHandle


def export_name(artifact: Artifact) -> str:
    """File name for an exported artifact: `<name><original suffix>`."""
    return f"{artifact.name}{artifact.suffix or f'.{artifact.format.value}'}"


def fetch(
    store: BlobStore,
    artifacts: Sequence[Artifact],
    out_dir: Path,
    *,
    link: bool = False,
    overwrite: bool = False,
) -> list[Path]:
    """Write each artifact to `out_dir/<name><suffix>`.

    Default is an independent, writable copy. `link=True` asks the store for a
    zero-copy hard link (local store, same filesystem); the result is read-only and
    *is* the stored blob, so it must never be modified.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    dests = [out_dir / export_name(a) for a in artifacts]
    if len(set(dests)) != len(dests):
        raise ValueError(f"artifacts would overwrite each other in {out_dir}: {sorted(d.name for d in dests)}")
    for dest in dests:
        if dest.exists() and not overwrite:
            raise FileExistsError(f"{dest} exists (use --force to replace)")
    for art, dest in zip(artifacts, dests, strict=True):
        if not store.exists(art.digest):
            raise FileNotFoundError(f"{art.name}: blob {art.digest} not in this store (wrong --blob-root, or evicted by GC?)")
        dest.unlink(missing_ok=True)
        if link:
            store.get_to(art.digest, dest)
            continue
        with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
            staged = store.get_to(art.digest, Path(tmp) / dest.name)
            shutil.copyfile(staged, dest)  # new inode with default (writable) permissions
    return dests


_EPILOG = """\
blob store location (first match wins):
  --blob-root PATH, then $BIOMECH_SIM_BLOB_ROOT, then ./.biomech_sim/blobs.
  Run from the workflow directory (e.g. workflows/knee_fe) to use its local store.

--link (not the default):
  Hard-links the stored blob instead of copying it: instant and uses no extra disk,
  but only works on the same filesystem as the store. The file is read-only and IS
  the stored artifact - never chmod or edit it, or the immutable record changes
  for every run that references it. Use plain copies for anything you will modify.

examples:
  python -m biomech_sim_core.fetch handles/demo001/run.json --list
  python -m biomech_sim_core.fetch handles/demo001/run.json xplt log -o /tmp/demo001
  python -m biomech_sim_core.fetch handles/demo001/mesh.json -o meshes/ --link
"""


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m biomech_sim_core.fetch",
        description="Export artifacts listed in a workflow handle file to named files.",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("handle", type=Path, help="handle JSON written by a workflow step")
    parser.add_argument("keys", nargs="*", help="artifact keys to export (default: all in the handle)")
    parser.add_argument("-o", "--out", type=Path, default=Path("."), help="output directory (default: .)")
    parser.add_argument("--blob-root", type=Path, help="local blob store root (see below)")
    parser.add_argument("--link", action="store_true", help="hard-link instead of copy (read-only; see below)")
    parser.add_argument("-f", "--force", action="store_true", help="replace existing output files")
    parser.add_argument("-l", "--list", action="store_true", help="list the handle's artifacts and exit")
    args = parser.parse_args(argv)

    try:
        handle = ArtifactHandle.read(args.handle)
        if args.list:
            for key, art in handle.artifacts.items():
                print(f"{key:20} {export_name(art):32} {art.size_bytes:>12,d} B  {art.digest}")
            return 0
        arts = [handle.one(k) for k in args.keys] if args.keys else list(handle.artifacts.values())
        store = LocalBlobStore(args.blob_root or Settings().blob_root)
        for path in fetch(store, arts, args.out, link=args.link, overwrite=args.force):
            print(path)
    except (KeyError, FileExistsError, FileNotFoundError, ValueError) as e:
        parser.exit(1, f"error: {e}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
