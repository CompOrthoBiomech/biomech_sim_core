"""Blob store interface: content-addressed, write-once bytes.

Invariants (see docs/adr/0003-content-addressed-blobs.md):
  * Keys are digests. A blob is never modified after it is written.
  * `put` is idempotent: re-putting identical bytes is a no-op.
  * The catalog may only reference a blob AFTER `put` has returned. Hence a
    crash can leave an *orphan blob* (harmless, collected by GC) but never a
    *dangling artifact* (catalog row pointing at missing bytes).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, Protocol

CHUNK = 8 * 1024 * 1024


def hash_file(path: Path) -> tuple[str, int]:
    """Return (digest, size) of a file, streaming in chunks."""
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
            size += len(chunk)
    return "sha256:" + h.hexdigest(), size


class BlobStore(Protocol):
    def put_file(self, path: Path) -> tuple[str, int]:
        """Store a file; return (digest, size). Idempotent."""
        ...

    def exists(self, digest: str) -> bool: ...

    def open(self, digest: str) -> BinaryIO:
        """A read-only, seekable file object for a blob, so readers (e.g. h5py) fetch
        only the byte ranges they need (ADR-0014). Raises FileNotFoundError when the
        blob is not stored."""
        ...

    def get_to(self, digest: str, dest: Path) -> Path:
        """Materialise a blob at `dest` (copy, or hardlink when possible)."""
        ...

    def iter_digests(self) -> Iterator[tuple[str, datetime]]:
        """All stored digests with their write time (used by GC)."""
        ...

    def delete(self, digest: str) -> None:
        """Only GC may call this."""
        ...
