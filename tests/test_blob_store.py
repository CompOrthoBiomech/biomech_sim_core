"""LocalBlobStore listing and deletion only ever touch real blobs (GC safety)."""

from __future__ import annotations

import os

import pytest

from biomech_sim_core.storage.local import LocalBlobStore


def test_iter_digests_lists_only_real_blobs_despite_stray_links(tmp_path):
    store = LocalBlobStore(tmp_path / "blobs")
    digests = []
    for i in range(3):
        f = tmp_path / f"f{i}"
        f.write_bytes(bytes([i]) * 10)
        digests.append(store.put_file(f)[0])
    base = store.root / "sha256"
    # debris seen in a real store after troubleshooting: a self-loop and digest-named
    # links at the wrong level, plus a stray file
    os.symlink(base, base / "sha256")
    hexd = digests[0].split(":")[1]
    os.symlink(store.local_path(digests[0]), base / hexd)
    (base / hexd[:2] / "notes.txt").write_text("x")
    listed = [d for d, _ in store.iter_digests()]
    assert sorted(listed) == sorted(digests)

    with pytest.raises(ValueError):
        store.delete("sha256:" + hexd[:2])  # a fake "digest" must never reach the filesystem
    store.delete(digests[1])
    assert not store.exists(digests[1]) and store.exists(digests[0])
    assert (base / hexd[:2]).is_dir() and os.access(base / hexd[:2], os.X_OK)
