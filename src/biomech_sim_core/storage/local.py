"""Filesystem blob store. Works on a workstation, NAS, or HPC parallel FS.

Layout: <root>/sha256/ab/cd/abcdef...   (two-level fan-out, read-only files)
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

from .base import hash_file


class LocalBlobStore:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        (self.root / "sha256").mkdir(parents=True, exist_ok=True)
        (self.root / "tmp").mkdir(exist_ok=True)

    def _path(self, digest: str) -> Path:
        algo, hexd = digest.split(":", 1)
        return self.root / algo / hexd[:2] / hexd[2:4] / hexd

    def local_path(self, digest: str) -> Path:
        """The blob's file in the store, for reading in place (read-only; never write
        to it). Raises FileNotFoundError when the blob is not stored (e.g. evicted)."""
        path = self._path(digest)
        if not path.is_file():
            raise FileNotFoundError(f"blob {digest} is not in {self.root}")
        return path

    def open(self, digest: str) -> BinaryIO:
        """The blob, open for reading (seekable; read in place)."""
        return self.local_path(digest).open("rb")

    def put_file(self, path: Path) -> tuple[str, int]:
        path = Path(path)
        digest, size = hash_file(path)
        dest = self._path(digest)
        if dest.exists():
            return digest, size
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Copy to a temp file on the same filesystem, then atomic rename, so a
        # half-written blob is never visible under its digest.
        fd, tmp = tempfile.mkstemp(dir=self.root / "tmp")
        os.close(fd)
        try:
            shutil.copyfile(path, tmp)
            os.chmod(tmp, 0o444)
            os.replace(tmp, dest)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return digest, size

    def exists(self, digest: str) -> bool:
        return self._path(digest).exists()

    def get_to(self, digest: str, dest: Path) -> Path:
        src = self._path(digest)
        if not src.exists():
            raise FileNotFoundError(digest)
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(src, dest)  # zero-copy when on the same FS (files are read-only)
        except OSError:
            shutil.copyfile(src, dest)
        return dest

    def iter_digests(self) -> Iterator[tuple[str, datetime]]:
        base = self.root / "sha256"
        for p in base.glob("*/*/*"):
            mtime = datetime.fromtimestamp(p.stat().st_mtime, tz=UTC)
            yield f"sha256:{p.name}", mtime

    def delete(self, digest: str) -> None:
        p = self._path(digest)
        if p.exists():
            os.chmod(p, 0o644)
            p.unlink()
