"""How a workflow run ended, and starting clean after an aborted one (ADR-0019).

Every run keeps a *journal* in its study, `.snakemake/biomech_sim_runs/<run id>/`, next
to the Snakemake metadata it has to restore:

    journal.json            the run's state (`JournalState`)
    lock                    locked by the main process for as long as it lives
    jobs                    locked (shared) by every job process while it lives
    before/<kind>/<handle>  the handles, and what Snakemake remembers about them, at the start
    after/<kind>/<handle>   the same for what an aborted run left behind, so it can be resumed

A run that completes or fails deletes its journal. A run that is stopped puts back the
handles it replaced (`settle`). A run that dies without a chance to do so (power cut,
SIGKILL) leaves a journal that nobody has locked, and the next run settles it. If one of its
steps is still going, the next run refuses to start: Snakemake's clean-up in that step
would delete the handle that was put back.

Only handles the aborted run wrote or deleted are put back (handles name their run), so
another workflow running in the same study is left alone. Artifacts, activities and their
records are never touched: they stay in the catalog, as made by an aborted run.

Snakemake decides what to re-run from its metadata (code, parameters) as well as from the
files, so both are put back together, with the files' original times. This reads its
default file-based metadata, not the optional database.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import socket
from base64 import urlsafe_b64encode
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import IO, Literal
from uuid import UUID

from pydantic import Field

from .models.common import BioSimModel, utcnow

#: The journal of the run a job belongs to, inherited by every job.
JOURNAL_ENV = "BIOMECH_SIM_RUN_JOURNAL"

_Side = Literal["before", "after"]


_held: list[IO[str]] = []  # locks this process keeps until it ends


class OrphanedJobsError(RuntimeError):
    """A run died, but steps it started are still running."""


class AbortedRunError(RuntimeError):
    """A job outlived its run: the run was aborted, so its outputs no longer count."""


class JournalState(BioSimModel):
    run_id: UUID
    workflow_name: str
    host: str
    started_at: datetime
    #: Handles directory, as in the Snakefile (relative to the study root).
    handles: str
    state: Literal["running", "aborted"] = "running"
    #: The aborted ending is in the catalog.
    recorded: bool = False
    #: Aborted runs: which handles are in place, the ones from before the run or the run's own.
    in_place: _Side = "after"
    #: Handles (relative to `handles`) the aborted run wrote or deleted.
    touched: list[str] = Field(default_factory=list)


class RunJournal:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.root = path.parents[2]  # <root>/.snakemake/biomech_sim_runs/<run id>
        self._lock: IO[str] | None = None

    # -- finding and creating ------------------------------------------------------------
    @classmethod
    def create(cls, root: Path, run_id: UUID, workflow_name: str, handles: str) -> RunJournal:
        """Start a run's journal: copy the current handles and lock it."""
        journal = cls(journals_dir(root) / str(run_id))
        journal.path.mkdir(parents=True)
        journal._lock = (journal.path / "lock").open("w")
        fcntl.flock(journal._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = JournalState(run_id=run_id, workflow_name=workflow_name, host=socket.gethostname(), started_at=utcnow(), handles=handles)
        for name in _names(root / handles):
            journal._save(state, name, "before")
        journal._write(state)  # last: a journal without it is incomplete and ignored
        return journal

    def read(self) -> JournalState:
        return JournalState.model_validate_json((self.path / "journal.json").read_bytes())

    def _write(self, state: JournalState) -> JournalState:
        tmp = self.path / "journal.json.tmp"
        tmp.write_text(state.model_dump_json(indent=2))
        tmp.replace(self.path / "journal.json")
        return state

    def update(self, **changes: object) -> JournalState:
        return self._write(self.read().model_copy(update=changes))

    def alive(self) -> bool | None:
        """Whether the run's main process still lives; None if it ran on another machine,
        where a lock cannot be relied on."""
        if self.read().host != socket.gethostname():
            return None
        return _locked(self.path / "lock", fcntl.LOCK_SH)

    def jobs_alive(self) -> bool:
        return _locked(self.path / "jobs", fcntl.LOCK_EX)

    def join(self) -> None:
        """This process is a job of the run: hold its lock until the process ends."""
        f = (self.path / "jobs").open("a")
        fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        _held.append(f)

    def release(self) -> None:
        if self._lock is not None:
            self._lock.close()
            self._lock = None

    def delete(self) -> None:
        self.release()
        shutil.rmtree(self.path, ignore_errors=True)

    # -- aborted runs ----------------------------------------------------------------------
    def settle(self) -> JournalState:
        """The run was aborted: keep what it left in `after`, put back what was there
        before. Safe to repeat if it is itself interrupted."""
        state = self.read()
        if state.state == "aborted":
            return state
        new = [n for n in self._touched(state) if n not in state.touched]
        for name in new:
            self._save(state, name, "after")
        state = self.update(touched=sorted([*state.touched, *new]))
        for name in state.touched:
            self._put(state, name, "before")
        return self.update(state="aborted", in_place="before")

    def arrange(self, side: _Side) -> JournalState:
        """Put the handles from before an aborted run, or the run's own (to resume it), in place."""
        state = self.read()
        if state.in_place == side:
            return state
        for name in state.touched:
            # changed since (by another workflow of the study): leave it
            if _content(self.root / state.handles / name) == _content(self.path / state.in_place / "handle" / name):
                self._put(state, name, side)
        return self.update(in_place=side)

    def _touched(self, state: JournalState) -> list[str]:
        """Handles this run wrote, and those that are gone (Snakemake deletes a step's
        outputs before running it)."""
        now = _names(self.root / state.handles)
        mine = [n for n in now if _run_of(self.root / state.handles / n) == str(state.run_id)]
        return sorted({*mine, *(set(_names(self.path / "before" / "handle")) - set(now))})

    def handle_before(self, name: str) -> Path | None:
        path = self.path / "before" / "handle" / name
        return path if path.exists() else None

    def _places(self, state: JournalState, name: str) -> dict[str, Path]:
        """A handle, and the files where Snakemake remembers how it was made."""
        key = (Path(state.handles) / name).as_posix()
        snakemake = self.root / ".snakemake"
        return {
            "handle": self.root / state.handles / name,
            "metadata": _record_path(snakemake / "metadata", key),
            "incomplete": _record_path(snakemake / "incomplete", key),
        }

    def _save(self, state: JournalState, name: str, side: _Side) -> None:
        for kind, path in self._places(state, name).items():
            if path.is_file():
                _copy(path, self.path / side / kind / name)

    def _put(self, state: JournalState, name: str, side: _Side) -> None:
        for kind, path in self._places(state, name).items():
            saved = self.path / side / kind / name
            if saved.is_file():
                _copy(saved, path)
            else:
                path.unlink(missing_ok=True)


def _locked(path: Path, probe: int) -> bool:
    """Whether another process (or open file) holds a lock that conflicts with `probe`."""
    if not path.exists():
        return False
    with path.open() as f:
        try:
            fcntl.flock(f, probe | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def join_run() -> None:
    """In a job: keep the next run from starting while this process lives."""
    path = os.environ.get(JOURNAL_ENV)
    if path and (Path(path) / "journal.json").exists():
        with contextlib.suppress(OSError):  # no locks on this file system, or a probe just then
            RunJournal(Path(path)).join()


def journals_dir(root: Path) -> Path:
    return root / ".snakemake" / "biomech_sim_runs"


def journals(root: Path) -> Iterator[RunJournal]:
    """A study's journals: runs that are running, died, or were aborted and can be resumed."""
    for path in sorted(journals_dir(root).glob("*/journal.json")):
        yield RunJournal(path.parent)


def check_not_aborted(run_id: UUID | None) -> None:
    """Raise AbortedRunError if this job's run has been aborted: a job that outlives its
    run (e.g. after SIGKILL of Snakemake) must not replace the restored handles."""
    path = os.environ.get(JOURNAL_ENV)
    if run_id is None or not path or Path(path).name != str(run_id):
        return
    try:
        aborted = RunJournal(Path(path)).read().state == "aborted"
    except FileNotFoundError:
        aborted = True  # settled, and a later run has cleared it
    if aborted:
        raise AbortedRunError(f"workflow run {run_id} was aborted; this job's outputs are not used")


def handle_files(root: Path, handles: str = "handles") -> dict[str, Path]:
    """Name -> file of a study's current handles. Those of a run that died without being
    settled yet are the ones from before it."""
    out = {n: root / handles / n for n in _names(root / handles)}
    for journal in journals(root):
        state = journal.read()
        if state.state != "running" or state.handles != handles or journal.alive() is not False:
            continue
        for name in journal._touched(state):
            before = journal.handle_before(name)
            if before is not None:
                out[name] = before
            else:
                out.pop(name, None)
    return dict(sorted(out.items()))


def _names(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.json"))


def _content(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


def _run_of(path: Path) -> str | None:
    try:
        content = json.loads(path.read_bytes())
    except (ValueError, FileNotFoundError):
        return None
    return content.get("workflow_run_id") if isinstance(content, dict) else None


def _copy(source: Path, dest: Path) -> None:
    """Copy with its times (Snakemake compares them), replacing `dest` in one step."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".restoring")
    shutil.copy2(source, tmp)
    tmp.replace(dest)


def _record_path(folder: Path, key: str) -> Path:
    """Where Snakemake keeps its record of an output (snakemake.persistence.file)."""
    name = urlsafe_b64encode(key.encode()).decode()
    size = (os.pathconf(folder, "PC_NAME_MAX") if folder.exists() else 255) - 1
    parts = [name[i : i + size] for i in range(0, len(name), size)]
    return folder.joinpath(*("@" + p for p in parts[:-1]), parts[-1])
