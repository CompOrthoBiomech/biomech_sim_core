"""Find a study's FEBio results (HDF5 simulation_result artifacts) from its handles."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..models import FileFormat, SimulationResultMeta, UnitSystem
from ..storage.local import LocalBlobStore
from ..workflow import ArtifactHandle


@dataclass(frozen=True)
class ResultEntry:
    label: str  # handle path below handles/, e.g. "mesh_convergence/knee001/h1_0"
    path: Path  # the HDF5 blob, read in place
    units: UnitSystem
    converged: bool


def study_storage(study_root: Path) -> LocalBlobStore:
    """The study's blob store, from config/config.yaml (`storage.blob_root`, relative to
    the study root unless absolute)."""
    import os

    import yaml

    config = yaml.safe_load((study_root / "config" / "config.yaml").read_text())
    root = Path(os.path.expandvars(os.path.expanduser(str(config["storage"]["blob_root"]))))
    return LocalBlobStore(root if root.is_absolute() else study_root / root)


def find_results(study_root: Path | str, store: LocalBlobStore | None = None) -> list[ResultEntry]:
    """Every HDF5 simulation result referenced by a handle under <study>/handles, whose
    blob is in the store (evicted blobs are skipped)."""
    study_root = Path(study_root)
    store = store or study_storage(study_root)
    out = []
    for handle_path in sorted((study_root / "handles").rglob("*.json")):
        try:
            handle = ArtifactHandle.read(handle_path)
        except ValueError:
            continue  # not an artifact handle (e.g. some other JSON)
        for key, art in handle.artifacts.items():
            if art.format != FileFormat.HDF5 or not isinstance(art.metadata, SimulationResultMeta):
                continue
            try:
                path = store.local_path(art.digest)
            except FileNotFoundError:
                continue
            label = str(handle_path.parent.relative_to(study_root / "handles"))
            if len(handle.artifacts) > 1:
                label += f" ({key})"
            out.append(ResultEntry(label, path, art.metadata.units, art.metadata.converged))
    return out
