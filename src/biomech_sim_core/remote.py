"""Run a solver on a remote Windows machine over SSH (ADR-0018).

For workstations without a scheduler; a Slurm cluster uses Snakemake's executor instead.
Needs an SSH alias that logs in without prompts, with PowerShell as the remote shell.
Everything else (provenance, blobs, catalog) stays on the calling machine::

  probe   which executable, its hash, and which machine
  run     copy the inputs to a job folder -> start the job -> wait -> copy the outputs back,
          check their hashes -> delete the job folder

The job is started through WMI, outside the SSH session's process tree, because Windows
kills a session's processes when it closes. So the connection may drop during a solve:
waiting just resumes when it is back.

`run_job` does that from a process of its own (`python -m biomech_sim_core.remote`), as a
local solver would be. Snakemake runs steps in a worker thread, which no signal reaches; a
process in the terminal's group gets the Ctrl-C and stops the remote job. It also stops it
when the calling process is gone (killed).
"""

from __future__ import annotations

import base64
import html
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pydantic import Field

from .models import PhiLevel, ToolVersion
from .models.common import BioSimModel
from .storage.base import hash_file

_SSH_OPTIONS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4"]
#: ssh's own exit code when the connection (not the remote command) failed; scp's too.
_CONNECTION_FAILED = 255
_LOST = re.compile(r"lost connection|connection (closed|reset|timed out|refused)|broken pipe|timeout, server", re.IGNORECASE)


class RemoteConfig(BioSimModel):
    """The workflow config's `remote_febio` section. Kept out of `febio`, whose settings
    Snakemake compares: where a solve ran must not make finished results out of date."""

    #: SSH alias (~/.ssh/config). No user names or addresses here: studies are shared.
    host: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    executable: str = "febio4"  # on the remote PATH, or an absolute path
    #: Parent of the job folders, relative to the remote home.
    directory: str = Field(default="febio_jobs", pattern=r"^[A-Za-z0-9_][A-Za-z0-9_/-]*$")
    poll_seconds: float = Field(default=15, gt=0)
    #: Give up after this long without a connection (the remote job is then left running).
    max_outage_minutes: float = Field(default=240, ge=0)
    #: Privacy levels that may be copied to the machine (ADR-0006).
    phi_levels: frozenset[PhiLevel] = frozenset({PhiLevel.DEIDENTIFIED, PhiLevel.SYNTHETIC})


class RemoteError(RuntimeError):
    """The remote machine could not do what was asked."""


class RemoteConnectionError(RemoteError):
    """No connection: the remote state is unknown."""


class RemoteMachine(BioSimModel):
    """What ran the job; recorded with the activity, whose own `host` is the caller."""

    host: str
    computer_name: str
    platform: str
    cpu: str
    cores: int


class RemoteResult(BioSimModel):
    returncode: int
    output: str  # stdout and stderr


def quote(value: str) -> str:
    """A PowerShell single-quoted literal."""
    return "'" + value.replace("'", "''") + "'"


def readable(text: str) -> str:
    """PowerShell writes errors to a pipe as XML ("CLIXML"): the message in it."""
    if not text.startswith("#< CLIXML"):
        return text.strip()
    lines = re.findall(r'<S S="Error">(.*?)</S>', text, re.DOTALL)
    return re.sub(r"\s+", " ", html.unescape("".join(lines)).replace("_x000D__x000A_", " ")).strip()


class Ssh:
    """PowerShell commands and file copies on one host."""

    def __init__(self, host: str) -> None:
        self.host = host

    def _run(self, args: list[str], what: str) -> str:
        try:
            # own session: a Ctrl-C in the terminal must not reach ssh while it stops the remote job
            out = subprocess.run(
                args, capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL, check=False, start_new_session=True
            )
        except OSError as exc:
            raise RemoteError(f"{self.host}: cannot run {args[0]}: {exc}") from exc
        # < 0: ssh was killed; scp reports a connection lost during a copy as exit 1
        lost = args[0] == "scp" and _LOST.search(out.stderr)
        if out.returncode == _CONNECTION_FAILED or out.returncode < 0 or (out.returncode != 0 and lost):
            raise RemoteConnectionError(f"{self.host}: no connection ({what}): {out.stderr.strip()}")
        if out.returncode != 0:
            raise RemoteError(f"{self.host}: {what} failed (exit {out.returncode}): {readable(out.stderr or out.stdout)}")
        return out.stdout

    def powershell(self, script: str, what: str) -> str:
        # encoded: quotes and spaces don't survive the local shell -> ssh -> PowerShell chain
        script = "$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'\n" + script
        encoded = base64.b64encode(script.encode("utf-16-le")).decode()
        return self._run(
            [
                "ssh",
                *_SSH_OPTIONS,
                self.host,
                f"powershell -NoProfile -NonInteractive -OutputFormat Text -EncodedCommand {encoded}; exit $LASTEXITCODE",
            ],
            what,
        )

    def put(self, source: Path, dest: str) -> None:
        self._run(["scp", "-q", *_SSH_OPTIONS, str(source), f"{self.host}:{dest}"], f"copying {source.name} there")

    def get(self, source: str, dest: Path) -> None:
        self._run(["scp", "-q", *_SSH_OPTIONS, f"{self.host}:{source}", str(dest)], f"copying {dest.name} back")


_PROBE = """
$exe = (Get-Command {executable} -CommandType Application | Select-Object -First 1).Source
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
@{{ path = $exe; sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $exe).Hash; computer_name = $env:COMPUTERNAME
   platform = [Environment]::OSVersion.VersionString; cpu = $cpu.Name.Trim(); cores = [int]$cpu.NumberOfCores }} | ConvertTo-Json -Compress
"""

#: The job itself. exit.txt appears (by rename, so never half-written) when it has ended.
_JOB = """Set-Location -LiteralPath $PSScriptRoot
{env}
& {executable} {args} *> output.txt
Set-Content -Path exit.tmp -Value $LASTEXITCODE
Move-Item exit.tmp exit.txt
"""

_PREPARE = "New-Item -ItemType Directory -Path (Join-Path $HOME {folder}) | Out-Null"

# Below-normal priority (16384): someone may be working at the machine.
_START = """
$job = Join-Path (Join-Path $HOME {folder}) 'job.ps1'
$startup = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{{ PriorityClass = [uint32]16384; ShowWindow = [uint16]0 }}
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{{
  CommandLine = "powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$job`""; ProcessStartupInformation = $startup }}
if ($r.ReturnValue -ne 0) {{ throw "Win32_Process.Create returned $($r.ReturnValue)" }}
$r.ProcessId
"""

# The process is looked up before exit.txt: a job that ends in between counts as ended, not
# lost. The command line is checked because Windows reuses process ids.
_STATUS = """
$dir = Join-Path $HOME {folder}
$p = Get-CimInstance Win32_Process -Filter 'ProcessId = {pid}'
$alive = [bool]($p -and $p.CommandLine -like {pattern})
$exit = Join-Path $dir 'exit.txt'
$code = $null
if (Test-Path -LiteralPath $exit) {{ $code = [int](Get-Content -LiteralPath $exit -Raw).Trim() }}
@{{ alive = $alive; returncode = $code }} | ConvertTo-Json -Compress
"""

# By job folder, not process id: an interrupted start may never have told us the id.
_STOP = """
Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" | Where-Object {{ $_.CommandLine -like {pattern} }} |
  ForEach-Object {{ cmd /c "taskkill /PID $($_.ProcessId) /T /F >nul 2>&1" }}
exit 0
"""

_HASHES = """
$dir = Join-Path $HOME {folder}
$out = @{{}}
foreach ($f in @({files})) {{
  $path = Join-Path $dir $f
  if (Test-Path -LiteralPath $path) {{ $out[$f] = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash }}
}}
$out | ConvertTo-Json -Compress
"""

_REMOVE = "Remove-Item -LiteralPath (Join-Path $HOME {folder}) -Recurse -Force"


@contextmanager
def _one_interrupt() -> Generator[None]:
    """Ctrl-C and SIGTERM (Snakemake stopping its jobs) raise once; repeats are ignored, so
    they cannot cut the clean-up short. Terminal, uv and Snakemake may each send one."""
    if threading.current_thread() is not threading.main_thread():
        yield  # signal handlers can only be set in the main thread
        return
    stopping = False

    def stop(signum: int, frame: Any) -> None:
        nonlocal stopping
        if not stopping:
            stopping = True
            raise KeyboardInterrupt(f"signal {signum}")

    previous = {s: signal.signal(s, stop) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)


class RemoteRunner:
    def __init__(self, config: RemoteConfig, ssh: Ssh | None = None, parent: int | None = None) -> None:
        self.config = config
        self.ssh = ssh or Ssh(config.host)
        self.parent = parent  # stop when this is no longer our parent process

    def _pause(self) -> None:
        if self.parent is not None and os.getppid() != self.parent:
            raise KeyboardInterrupt("the calling process is gone")
        time.sleep(self.config.poll_seconds)

    def probe(self, name: str, version: str = "unknown") -> tuple[ToolVersion, RemoteMachine]:
        """The remote executable (path and content hash, as `probe_tool`) and machine."""
        info = json.loads(self.ssh.powershell(_PROBE.format(executable=quote(self.config.executable)), f"looking for {self.config.executable}"))
        path, digest = f"{self.config.host}:{info.pop('path')}", "sha256:" + info.pop("sha256").lower()
        return ToolVersion(name=name, version=version, path=path, digest=digest), RemoteMachine(host=self.config.host, **info)

    def check_privacy(self, level: PhiLevel) -> None:
        if level not in self.config.phi_levels:
            raise RemoteError(
                f"{level.value} data may not be copied to {self.config.host}; remote_febio.phi_levels allows {sorted(v.value for v in self.config.phi_levels)} (ADR-0006)"
            )

    def run(
        self,
        job_id: str,
        tool: ToolVersion,
        args: Sequence[str],
        *,
        inputs: Mapping[str, Path],
        outputs: Mapping[str, Path],
        env: Mapping[str, str],
    ) -> RemoteResult:
        """Run `tool args` in a new folder `<directory>/<job_id>`. `inputs` / `outputs`: file
        name there -> local path; an output the job did not write is skipped."""
        assert tool.path is not None
        folder = f"{self.config.directory}/{job_id}"
        job = _JOB.format(
            env="\n".join(f"$env:{k} = {quote(v)}" for k, v in env.items()),
            executable=quote(tool.path.removeprefix(f"{self.config.host}:")),
            args=" ".join(quote(a) for a in args),
        )
        ended = False
        keep = False  # leave the remote folder for a person to look at
        with _one_interrupt():
            try:
                self.ssh.powershell(_PREPARE.format(folder=quote(folder)), "creating the job folder")
                script = next(iter(outputs.values())).parent / "job.ps1"
                script.write_text(job, encoding="utf-8-sig")  # PowerShell 5.1 needs the BOM
                for name, path in {**inputs, "job.ps1": script}.items():
                    self.ssh.put(path, f"{folder}/{name}")
                self._check_hashes(folder, {**inputs, "job.ps1": script}, "upload")
                pid = int(self.ssh.powershell(_START.format(folder=quote(folder)), "starting the job"))
                returncode = self._wait(folder, job_id, pid)
                ended = True
                keep = True  # until the outputs are safely here
                text = self._fetch(folder, outputs)
                keep = False
            except RemoteConnectionError:
                keep = True  # unknown state: touch nothing
                raise
            finally:
                if not keep:
                    self._clean_up(folder, job_id, stop=not ended)
        return RemoteResult(returncode=returncode, output=text)

    def _wait(self, folder: str, job_id: str, pid: int) -> int:
        script = _STATUS.format(folder=quote(folder), pid=pid, pattern=quote(f"*{job_id}*"))
        while True:
            status = json.loads(self._patiently(lambda: self.ssh.powershell(script, "checking the job")))
            if status["returncode"] is not None:
                return int(status["returncode"])
            if not status["alive"]:
                raise RemoteError(f"{self.config.host}: the job ended without an exit code (stopped, logged off or restarted?)")
            self._pause()

    def _patiently(self, action: Any) -> Any:
        """Retry while there is no connection, up to `max_outage_minutes`."""
        lost: float | None = None
        while True:
            try:
                return action()
            except RemoteConnectionError:
                now = time.monotonic()
                lost = lost if lost is not None else now
                if now - lost >= 60 * self.config.max_outage_minutes:
                    raise
                self._pause()

    def _hashes(self, folder: str, names: Sequence[str]) -> dict[str, str]:
        script = _HASHES.format(folder=quote(folder), files=", ".join(quote(n) for n in names))
        found = json.loads(self._patiently(lambda: self.ssh.powershell(script, "hashing files")))
        return {name: "sha256:" + digest.lower() for name, digest in found.items()}

    def _check_hashes(self, folder: str, files: Mapping[str, Path], what: str, remote: Mapping[str, str] | None = None) -> None:
        remote = remote if remote is not None else self._hashes(folder, list(files))
        if bad := [name for name, path in files.items() if remote.get(name) != hash_file(path)[0]]:
            raise RemoteError(f"{self.config.host}: {what} of {bad} does not match the original")

    def _fetch(self, folder: str, outputs: Mapping[str, Path]) -> str:
        output_txt = next(iter(outputs.values())).parent / "output.txt"
        wanted = {**outputs, "output.txt": output_txt}
        remote = self._hashes(folder, list(wanted))
        files = {name: path for name, path in wanted.items() if name in remote}
        for name, path in files.items():
            self._patiently(lambda name=name, path=path: self.ssh.get(f"{folder}/{name}", path))
        self._check_hashes(folder, files, "download", remote)
        if not output_txt.exists():
            return ""
        raw = output_txt.read_bytes()  # PowerShell 5.1 redirects to UTF-16
        return raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8", errors="replace")

    def _clean_up(self, folder: str, job_id: str, stop: bool) -> None:
        """Stop the job if it runs, and delete its folder. Never hides the real error."""
        try:
            if stop:
                self.ssh.powershell(_STOP.format(pattern=quote(f"*{job_id}*")), "stopping the job")
                time.sleep(1)  # Windows releases the files a moment later
            self.ssh.powershell(_REMOVE.format(folder=quote(folder)), "deleting the job folder")
        except RemoteError as exc:
            print(f"biomech_sim_core: {folder} on {self.config.host} was not cleaned up: {exc}", file=sys.stderr)


class _Job(BioSimModel):
    """What `run_job` sends to its process."""

    config: RemoteConfig
    job_id: str
    tool: ToolVersion
    args: list[str]
    inputs: dict[str, Path]
    outputs: dict[str, Path]
    env: dict[str, str]


class _Answer(BioSimModel):
    result: RemoteResult | None = None
    error: str | None = None


def run_job(
    config: RemoteConfig,
    job_id: str,
    tool: ToolVersion,
    args: Sequence[str],
    *,
    inputs: Mapping[str, Path],
    outputs: Mapping[str, Path],
    env: Mapping[str, str],
) -> RemoteResult:
    """`RemoteRunner.run` in a process of its own (see the module docstring)."""
    job = _Job(config=config, job_id=job_id, tool=tool, args=list(args), inputs=dict(inputs), outputs=dict(outputs), env=dict(env))
    proc = subprocess.Popen([sys.executable, "-m", "biomech_sim_core.remote"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        stdout, _ = proc.communicate(job.model_dump_json())
    except BaseException:
        proc.terminate()  # not kill: it still has to stop the remote job
        proc.wait(timeout=120)
        raise
    if not stdout.strip():
        raise RemoteError(
            f"{config.host}: the process watching the remote job ended (exit {proc.returncode}); check for {config.directory}/{job_id} there"
        )
    answer = _Answer.model_validate_json(stdout.strip().splitlines()[-1])
    if answer.result is None:
        raise RemoteError(answer.error or "unknown error")
    return answer.result


def _main() -> int:
    parent = os.getppid()
    job = _Job.model_validate_json(sys.stdin.read())
    runner = RemoteRunner(job.config, parent=parent)
    try:
        answer = _Answer(result=runner.run(job.job_id, job.tool, job.args, inputs=job.inputs, outputs=job.outputs, env=job.env))
    except KeyboardInterrupt as exc:
        answer = _Answer(error=f"{job.config.host}: stopped ({exc})")
    except RemoteError as exc:
        answer = _Answer(error=str(exc))
    print(answer.model_dump_json(), flush=True)
    return 0 if answer.result else 1


if __name__ == "__main__":
    sys.exit(_main())
