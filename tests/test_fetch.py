from __future__ import annotations

import os

import pytest

from biomech_sim_core.fetch import main
from biomech_sim_core.models import FileFormat, LogMeta
from biomech_sim_core.storage import LocalBlobStore
from biomech_sim_core.workflow import ArtifactHandle


@pytest.fixture
def handle(world, tmp_path):
    """A handle with one artifact produced through the Tracker, plus the ingested CT."""
    with world["tracker"].activity("solve", "simulation") as act:
        (act.workdir / "run.log").write_text("N O R M A L   T E R M I N A T I O N\n")
        log = act.produce(act.workdir / "run.log", name="febio_log", format=FileFormat.TEXT, metadata=LogMeta(stream="solver"))
    path = tmp_path / "handles" / "run.json"
    ArtifactHandle(activity_id=act.id, artifacts={"log": log, "ct": world["ct"]}).write(path)
    return path


def _blob(world, art) -> os.stat_result:
    store: LocalBlobStore = world["store"]
    return store._path(art.digest).stat()


def test_default_copy_is_independent_and_writable(world, handle, tmp_path):
    out = tmp_path / "out"
    assert main([str(handle), "log", "-o", str(out), "--blob-root", str(world["store"].root)]) == 0
    dest = out / "febio_log.log"
    assert dest.read_text().startswith("N O R M A L")
    log = ArtifactHandle.read(handle).one("log")
    assert dest.stat().st_ino != _blob(world, log).st_ino
    dest.write_text("edited")  # editing the copy must not touch the stored blob
    assert world["store"]._path(log.digest).read_text().startswith("N O R M A L")


def test_link_shares_the_blob_and_is_read_only(world, handle, tmp_path):
    out = tmp_path / "out"
    assert main([str(handle), "-o", str(out), "--link", "--blob-root", str(world["store"].root)]) == 0
    ct = ArtifactHandle.read(handle).one("ct")
    dest = out / "knee_ct.nrrd"  # all keys exported when none given; suffix from format
    assert (out / "febio_log.log").exists()
    assert dest.stat().st_ino == _blob(world, ct).st_ino
    assert not os.access(dest, os.W_OK)


def test_errors_exit_cleanly(world, handle, tmp_path, capsys):
    root = ["--blob-root", str(world["store"].root)]
    out = tmp_path / "out"
    with pytest.raises(SystemExit) as e:
        main([str(handle), "nope", "-o", str(out), *root])
    assert e.value.code == 1 and "no artifact 'nope'" in capsys.readouterr().err

    assert main([str(handle), "log", "-o", str(out), *root]) == 0
    with pytest.raises(SystemExit):
        main([str(handle), "log", "-o", str(out), *root])
    assert "--force" in capsys.readouterr().err
    assert main([str(handle), "log", "-o", str(out), "--force", *root]) == 0

    with pytest.raises(SystemExit):
        main([str(handle), "log", "-o", str(tmp_path / "o2"), "--blob-root", str(tmp_path / "empty")])
    assert "not in this store" in capsys.readouterr().err
