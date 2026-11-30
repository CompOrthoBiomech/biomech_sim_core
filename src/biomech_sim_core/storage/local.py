"""Filesystem blob store. Works on a workstation, NAS, or HPC parallel FS.

Layout: <root>/sha256/ab/cd/abcdef...   (two-level fan-out, read-only files)
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

from .base import hash_file

_HEX2 = re.compile(r"[0-9a-f]{2}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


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
        """Every stored blob: regular files at sha256/ab/cd/<64 hex digits> whose fan-out
        directories match the name. Anything else (stray symlinks, partial or foreign
        files) is not a blob and is skipped. A symlink loop in the store (e.g.
        sha256/sha256 -> sha256/) once made this list each blob's directories as fake
        digests, which GC would then have planned to delete."""
        base = self.root / "sha256"
        for a in sorted(base.iterdir()) if base.is_dir() else ():
            if a.is_symlink() or not a.is_dir() or not _HEX2.fullmatch(a.name):
                continue
            for b in sorted(a.iterdir()):
                if b.is_symlink() or not b.is_dir() or not _HEX2.fullmatch(b.name):
                    continue
                for p in sorted(b.iterdir()):
                    if p.is_symlink() or not p.is_file() or not _HEX64.fullmatch(p.name) or p.name[:4] != a.name + b.name:
                        continue
                    yield f"sha256:{p.name}", datetime.fromtimestamp(p.stat().st_mtime, tz=UTC)

    def delete(self, digest: str) -> None:
        if not _DIGEST.fullmatch(digest):
            raise ValueError(f"not a blob digest: {digest!r}")
        p = self._path(digest)
        if p.is_file() and not p.is_symlink():
            os.chmod(p, 0o644)
            p.unlink()
