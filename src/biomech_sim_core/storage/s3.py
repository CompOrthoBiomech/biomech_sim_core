"""S3-compatible blob store (AWS S3, Ceph RGW, SeaweedFS, Garage, ...).

TODO: implement with `obstore` (Rust-backed, fast multipart) or `fsspec/s3fs`.
Same key layout as LocalBlobStore: sha256/ab/cd/<hex>.

Notes:
  * Hash locally BEFORE upload; verify with a checksum header (x-amz-checksum-sha256).
  * Turn on bucket versioning + object lock (governance mode) for PHI-adjacent
    buckets so accidental deletes are recoverable.
  * MinIO Community Edition was archived in 2026 - do not build on it.
"""

from __future__ import annotations


class S3BlobStore:  # pragma: no cover - placeholder
    def __init__(self, bucket: str, prefix: str = "", **storage_options: str) -> None:
        raise NotImplementedError("S3BlobStore is a stub; see module docstring.")
