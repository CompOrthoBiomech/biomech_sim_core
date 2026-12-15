"""Remote solves (ADR-0018) without a remote machine: `FakeSsh` is its file system and job.
The PowerShell itself is only exercised against a real one."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from biomech_sim_core import remote
from biomech_sim_core.models import PhiLevel, ToolVersion
from biomech_sim_core.remote import RemoteConfig, RemoteConnectionError, RemoteError, RemoteRunner, Ssh, readable, run_job
from biomech_sim_core.storage.base import hash_file

CONFIG = RemoteConfig(host="box", poll_seconds=0.001, max_outage_minutes=1)
TOOL = ToolVersion(name="febio4", version="4.x", path="box:C:\\FEBio\\febio4.exe", digest="sha256:" + "0" * 64)
LOG = "FEBio version 4.13.0\n N O R M A L   T E R M I N A T I O N\n"


class FakeSsh(Ssh):
    """Answers by what the caller says it is doing. `polls` are the job's states in turn
    (an exception is raised); the outputs exist once it has ended."""

    def __init__(self, root: Path, polls: list[Any], outputs: dict[str, bytes]) -> None:
        super().__init__("box")
        self.root, self.polls, self.outputs = root, polls, outputs
        self.calls: list[str] = []
        self.corrupt = ""

    def _folder(self, script: str) -> Path:
        match = re.search(r"Join-Path \$HOME '([^']+)'", script)
        assert match
        return self.root / match[1]

    def powershell(self, script: str, what: str) -> str:
        self.calls.append(what)
        if what.startswith("looking for"):
            return json.dumps(
                {"path": "C:\\FEBio\\febio4.exe", "sha256": "AB" * 32, "computer_name": "BOX", "platform": "W", "cpu": "c", "cores": 24}
            )
        folder = self._folder(script) if "$HOME" in script else self.root
        if what == "creating the job folder":
            folder.mkdir(parents=True)
        elif what == "starting the job":
            return "42\r\n"
        elif what == "checking the job":
            state = self.polls.pop(0)
            if isinstance(state, BaseException):
                raise state
            if state["returncode"] is not None:
                for name, data in self.outputs.items():
                    (folder / name).write_bytes(data)
            return json.dumps(state)
        elif what == "hashing files":
            names = re.findall(r"'([^']+)'", script.split("@(", 1)[1].split(")", 1)[0])
            return json.dumps({n: hash_file(folder / n)[0].removeprefix("sha256:").upper() for n in names if (folder / n).exists()})
        elif what == "deleting the job folder":
            for f in folder.iterdir():
                f.unlink()
            folder.rmdir()
        return ""

    def put(self, source: Path, dest: str) -> None:
        (self.root / dest).write_bytes(source.read_bytes())

    def get(self, source: str, dest: Path) -> None:
        data = (self.root / source).read_bytes()
        dest.write_bytes(data[:-1] if dest.name == self.corrupt else data)


RUNNING, ENDED = {"alive": True, "returncode": None}, {"alive": False, "returncode": 0}


def solve(ssh: FakeSsh, tmp_path: Path, config: RemoteConfig = CONFIG) -> remote.RemoteResult:
    work = tmp_path / "work"
    work.mkdir()
    (work / "in.feb").write_text("model")
    outputs = {n: work / n for n in ("run.xplt", "run.log")}
    return RemoteRunner(config, ssh).run("job1", TOOL, ["-i", "it's.feb"], inputs={"model.feb": work / "in.feb"}, outputs=outputs, env={"N": "2"})


@pytest.fixture
def there(tmp_path) -> Path:
    (tmp_path / "there").mkdir()
    return tmp_path / "there"


def test_a_job_survives_a_lost_connection_and_is_cleaned_up(there, tmp_path):
    ssh = FakeSsh(there, [RUNNING, RemoteConnectionError("down"), RemoteConnectionError("down"), RUNNING, ENDED], {"run.xplt": b"x", "run.log": b"l"})
    ssh.outputs["output.txt"] = "hello".encode("utf-16")
    result = solve(ssh, tmp_path)
    assert result.returncode == 0 and result.output == "hello"
    assert (tmp_path / "work/run.xplt").read_bytes() == b"x"
    assert not list((there / "febio_jobs").iterdir()) and "stopping the job" not in ssh.calls
    job = (tmp_path / "work/job.ps1").read_text(encoding="utf-8-sig")
    assert "& 'C:\\FEBio\\febio4.exe' '-i' 'it''s.feb' *> output.txt" in job and "$env:N = '2'" in job


def test_an_interrupted_job_is_stopped(there, tmp_path):
    ssh = FakeSsh(there, [RUNNING, KeyboardInterrupt()], {})
    with pytest.raises(KeyboardInterrupt):
        solve(ssh, tmp_path)
    assert ssh.calls[-2:] == ["stopping the job", "deleting the job folder"] and not list((there / "febio_jobs").iterdir())


def test_a_long_outage_leaves_the_remote_job_alone(there, tmp_path):
    ssh = FakeSsh(there, [RUNNING, RemoteConnectionError("down")], {})
    with pytest.raises(RemoteConnectionError):
        solve(ssh, tmp_path, CONFIG.model_copy(update={"max_outage_minutes": 0}))
    assert "stopping the job" not in ssh.calls and (there / "febio_jobs/job1/model.feb").exists()


def test_a_job_that_vanished_is_an_error(there, tmp_path):
    with pytest.raises(RemoteError, match="without an exit code"):
        solve(FakeSsh(there, [RUNNING, {"alive": False, "returncode": None}], {}), tmp_path)


def test_a_damaged_download_is_an_error_and_the_original_is_kept(there, tmp_path):
    ssh = FakeSsh(there, [ENDED], {"run.xplt": b"xx", "run.log": b"l"})
    ssh.corrupt = "run.xplt"
    with pytest.raises(RemoteError, match=r"download of \['run.xplt'\]"):
        solve(ssh, tmp_path)
    assert (there / "febio_jobs/job1/run.xplt").read_bytes() == b"xx"


def test_config_and_messages():
    for bad in ({"host": "-oProxyCommand=x"}, {"host": "me@box"}, {"host": "box", "directory": "../x y"}, {"host": "box", "hots": 1}):
        with pytest.raises(ValidationError):
            RemoteConfig.model_validate(bad)
    with pytest.raises(RemoteError, match="limited data may not be copied to box"):
        RemoteRunner(CONFIG).check_privacy(PhiLevel.LIMITED)
    assert readable('#< CLIXML\n<Objs><S S="Error">no &lt;febio5&gt;_x000D__x000A_</S><S S="Error">here</S></Objs>') == "no <febio5> here"


def test_run_job_reports_errors_from_its_process(tmp_path, monkeypatch):
    """Through the real child process, with an ssh that never connects."""
    for name in ("ssh", "scp"):
        (tmp_path / name).write_text("#!/bin/sh\necho 'Connection timed out' >&2\nexit 255\n")
        (tmp_path / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    with pytest.raises(RemoteError, match="box: no connection .creating the job folder.: Connection timed out"):
        run_job(CONFIG, "job1", TOOL, [], inputs={}, outputs={"run.xplt": tmp_path / "run.xplt"}, env={})


def test_the_remote_profiles_config_is_valid():
    import yaml

    text = (Path(__file__).resolve().parents[1] / "template/config/remote.yaml").read_text()
    assert RemoteConfig.model_validate(yaml.safe_load(text)["remote_febio"]).host == "biomech-solver"
