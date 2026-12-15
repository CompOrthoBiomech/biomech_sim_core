"""Where the dashboard's data comes from (local mode, ADR-0014): study repos on disk.

Each study root has `config/config.yaml` (blob store and spool locations) and
`handles/` (the current artifacts of every step). Until the Postgres catalog exists,
the provenance is loaded from the study's spool into an in-memory catalog.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO
from uuid import UUID

from ..catalog.browse import Browser
from ..catalog.memory import InMemoryCatalog
from ..catalog.spool import ingest_spool
from ..models import Artifact, FileFormat, SimulationResultMeta, UnitSystem
from ..runs import handle_files, journals
from ..storage.local import LocalBlobStore
from ..workflow import ArtifactHandle


@dataclass(frozen=True)
class ResultEntry:
    """An HDF5 FEBio result to view, read in place from its blob store."""

    label: str  # e.g. the handle path below handles/: "mesh_convergence/knee001/h1_0"
    digest: str
    store: LocalBlobStore
    units: UnitSystem
    converged: bool

    def open(self) -> BinaryIO:
        return self.store.open(self.digest)

    @classmethod
    def of(cls, artifact: Artifact, store: LocalBlobStore, label: str | None = None) -> ResultEntry | None:
        """The entry for a viewable artifact (HDF5 simulation result with its blob in the
        store), else None."""
        if not is_viewable(artifact) or not store.exists(artifact.digest):
            return None
        meta = artifact.metadata
        assert isinstance(meta, SimulationResultMeta)
        return cls(label or artifact.name, artifact.digest, store, meta.units, meta.converged)


def is_viewable(artifact: Artifact) -> bool:
    return artifact.format == FileFormat.HDF5 and isinstance(artifact.metadata, SimulationResultMeta)


def _config(study_root: Path) -> dict:
    import yaml

    return yaml.safe_load((study_root / "config" / "config.yaml").read_text())


def _path(study_root: Path, value: str) -> Path:
    from ..workflow import expand_path

    p = Path(expand_path(value))
    return p if p.is_absolute() else study_root / p


def study_storage(study_root: Path) -> LocalBlobStore:
    """The study's blob store, from config/config.yaml (`storage.blob_root`, relative to
    the study root unless absolute)."""
    return LocalBlobStore(_path(study_root, str(_config(study_root)["storage"]["blob_root"])))


def current_artifacts(study_root: Path | str) -> dict[UUID, tuple[str, Artifact]]:
    """Artifact id -> (handle label, artifact) for every artifact in the study's handles.
    The label is the handle's directory below handles/, plus the key when a handle has
    several artifacts. After a run that died, they are the ones from before it (ADR-0019)."""
    study_root = Path(study_root)
    out: dict[UUID, tuple[str, Artifact]] = {}
    for name, path in handle_files(study_root).items():
        try:
            handle = ArtifactHandle.read(path)
        except ValueError:
            continue  # not an artifact handle (e.g. some other JSON)
        label = str(Path(name).parent)
        for key, art in handle.artifacts.items():
            out[art.id] = (f"{label} ({key})" if len(handle.artifacts) > 1 else label, art)
    return out


def find_results(study_root: Path | str, store: LocalBlobStore | None = None) -> list[ResultEntry]:
    """Every HDF5 simulation result referenced by a handle under <study>/handles, whose
    blob is in the store (evicted blobs are skipped)."""
    study_root = Path(study_root)
    store = store or study_storage(study_root)
    entries = (ResultEntry.of(art, store, label) for label, art in current_artifacts(study_root).values())
    return [e for e in entries if e is not None]


@dataclass
class Studies:
    """Study repos loaded for the dashboard: their catalog records, current artifacts
    and blob stores."""

    roots: list[Path]
    catalog: InMemoryCatalog = field(default_factory=InMemoryCatalog)
    current: dict[UUID, str] = field(default_factory=dict)
    stores: dict[UUID, LocalBlobStore] = field(default_factory=dict)  # study id -> store
    running: set[UUID] = field(default_factory=set)  # workflow runs that are alive

    @classmethod
    def load(cls, roots: list[Path | str]) -> Studies:
        out = cls([Path(r).resolve() for r in roots])
        for root in out.roots:
            storage = _config(root)["storage"]
            before = set(out.catalog.studies)
            if spool_dir := storage.get("spool_dir"):
                spool = _path(root, str(spool_dir))
                for d in (spool / "done", spool):  # already ingested elsewhere, then pending
                    if d.is_dir():
                        ingest_spool(d, out.catalog, move=False)
            store = study_storage(root)
            for study_id in set(out.catalog.studies) - before:
                out.stores[study_id] = store
            for journal in journals(root):
                state = journal.read()
                if state.state == "running" and journal.alive() is not False:  # None: on another machine
                    out.running.add(state.run_id)
            out.current |= {i: label for i, (label, _) in current_artifacts(root).items()}
        return out

    def browser(self) -> Browser:
        return Browser(self.catalog, self.current, self.running)

    def result_entry(self, artifact: Artifact) -> ResultEntry | None:
        store = self.stores.get(artifact.study_id)
        return None if store is None else ResultEntry.of(artifact, store, self.current.get(artifact.id))
