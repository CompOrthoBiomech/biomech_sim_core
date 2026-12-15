"""The Tracker: the one API pipeline code uses to read inputs and write outputs::

    tracker = Tracker(catalog, store, study_id=study.id)
    with tracker.activity("mesh_tibia", "meshing", parameters={"target_edge_mm": 0.8}) as act:
        seg_path = act.use(seg_artifact, role="segmentation")
        ... build mesh, write act.workdir / "tibia.vtu" ...
        mesh = act.produce(act.workdir / "tibia.vtu", name="tibia_mesh",
                           format=FileFormat.VTU, metadata=MeshMeta(...))

Guarantees:
  * Output bytes are stored in the blob store at `produce()` time.
  * Catalog rows (activity + usages + outputs) are written atomically on exit.
  * On exception the activity is recorded as FAILED with no outputs, then re-raised.
  * Output PHI level defaults to the most restrictive input PHI level.
"""

from __future__ import annotations

import os
import shutil
import socket
import tempfile
import traceback
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, overload
from uuid import UUID, uuid4

from pydantic import JsonValue, TypeAdapter

from ..catalog.base import CatalogWriter
from ..models import (
    Activity,
    ActivityStatus,
    Artifact,
    ArtifactMetadata,
    Blob,
    FileFormat,
    PhiLevel,
    SoftwareEnvironment,
    ToolVersion,
    Usage,
)
from ..models.common import utcnow
from ..storage.base import BlobStore
from .environment import capture_environment

_PHI_ORDER = [PhiLevel.SYNTHETIC, PhiLevel.DEIDENTIFIED, PhiLevel.LIMITED, PhiLevel.IDENTIFIED]


def _most_restrictive(levels: Sequence[PhiLevel]) -> PhiLevel:
    return max(levels, key=_PHI_ORDER.index) if levels else PhiLevel.DEIDENTIFIED


def _suffix(path: Path) -> str:
    """'.nii.gz' for 'ct.nii.gz', '.vtu' for 'tibia_tet4.vtu'."""
    if len(path.suffixes) >= 2 and path.suffixes[-1] in {".gz", ".bz2", ".zst"}:
        return "".join(path.suffixes[-2:])
    return path.suffix


class ActivityContext:
    def __init__(self, tracker: Tracker, activity_id: UUID, workdir: Path, subject_id: UUID | None) -> None:
        self._tracker = tracker
        self.id = activity_id
        self.workdir = workdir
        self.subject_id = subject_id
        self.inputs: list[Usage] = []
        self._input_artifacts: list[Artifact] = []
        self.outputs: list[Artifact] = []
        self.blobs: list[Blob] = []
        self._keep_on_failure: set[UUID] = set()  # output ids recorded even if the activity fails

    @overload
    def use(self, artifact: Artifact, role: str, materialize: Literal[True] = True) -> Path: ...
    @overload
    def use(self, artifact: Artifact, role: str, materialize: Literal[False]) -> None: ...
    @overload
    def use(self, artifact: Artifact, role: str, materialize: bool) -> Path | None: ...

    def use(self, artifact: Artifact, role: str, materialize: bool = True) -> Path | None:
        """Declare an input. Returns a local path to its bytes (read-only),
        or None when `materialize=False` (lineage only, no bytes fetched)."""
        self.inputs.append(Usage(artifact_id=artifact.id, role=role))
        self._input_artifacts.append(artifact)
        if not materialize:
            return None
        suffix = artifact.suffix or f".{artifact.format.value}"
        dest = self.workdir / "inputs" / role.replace(":", "_") / f"{artifact.name}{suffix}"
        return self._tracker.store.get_to(artifact.digest, dest)

    def produce(
        self,
        path: Path,
        *,
        name: str,
        format: FileFormat,
        metadata: ArtifactMetadata,
        subject_id: UUID | None = None,
        phi_level: PhiLevel | None = None,
        labels: Mapping[str, str] | None = None,
        keep_on_failure: bool | None = None,
    ) -> Artifact:
        """Store an output file and stage its catalog record. If the activity then
        fails, only outputs with `keep_on_failure` are recorded (with the failed
        activity); the default keeps logs (`LogMeta`), which say why it failed, and
        drops everything else (partial results)."""
        path = Path(path)
        digest, size = self._tracker.store.put_file(path)
        self.blobs.append(Blob(digest=digest, size_bytes=size))
        art = Artifact(
            study_id=self._tracker.study_id,
            subject_id=subject_id or self.subject_id,
            name=name,
            digest=digest,
            size_bytes=size,
            format=format,
            suffix=_suffix(path),
            phi_level=phi_level or _most_restrictive([a.phi_level for a in self._input_artifacts]),
            metadata=metadata,
            generated_by=self.id,
            labels=dict(labels or {}),
        )
        self.outputs.append(art)
        if keep_on_failure if keep_on_failure is not None else metadata.kind == "log":
            self._keep_on_failure.add(art.id)
        return art

    def kept_on_failure(self) -> tuple[list[Blob], list[Artifact]]:
        outputs = [a for a in self.outputs if a.id in self._keep_on_failure]
        digests = {a.digest for a in outputs}
        return [b for b in self.blobs if b.digest in digests], outputs


_PARAMS: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])


class Tracker:
    def __init__(
        self,
        catalog: CatalogWriter,
        store: BlobStore,
        study_id: UUID,
        *,
        agent_id: UUID | None = None,
        workflow_run_id: UUID | None = None,
        tools: Sequence[ToolVersion] = (),
        environment: SoftwareEnvironment | None = None,
        scratch_root: Path | None = None,
        keep_workdir: bool = False,
    ) -> None:
        self.catalog = catalog
        self.store = store
        self.study_id = study_id
        self.agent_id = agent_id
        self.workflow_run_id = workflow_run_id
        self.environment = environment or capture_environment(tools)
        self.catalog.upsert_environment(self.environment)
        self.scratch_root = scratch_root
        if scratch_root is not None:
            Path(scratch_root).mkdir(parents=True, exist_ok=True)
        self.keep_workdir = keep_workdir

    @contextmanager
    def activity(
        self,
        name: str,
        activity_type: str,
        *,
        parameters: Mapping[str, Any] | None = None,
        subject_id: UUID | None = None,
        code_ref: str | None = None,
    ) -> Generator[ActivityContext]:
        # Typed loosely so plain config dicts type-check; validated as JSON here, before
        # any work runs, so a bad value fails fast rather than after a long solve.
        params = _PARAMS.validate_python(dict(parameters or {}))
        activity_id = uuid4()
        started = utcnow()
        workdir = Path(tempfile.mkdtemp(prefix=f"{name}-", dir=self.scratch_root))
        ctx = ActivityContext(self, activity_id, workdir, subject_id)
        common: dict[str, Any] = {
            "id": activity_id,
            "study_id": self.study_id,
            "name": name,
            "activity_type": activity_type,
            "workflow_run_id": self.workflow_run_id,
            "subject_id": subject_id,
            "agent_id": self.agent_id,
            "environment_id": self.environment.id,
            "parameters": params,
            "started_at": started,
            "host": socket.gethostname(),
            "code_ref": code_ref,
        }
        try:
            yield ctx
        except BaseException as exc:
            failed = Activity(
                **common,
                inputs=ctx.inputs,
                status=ActivityStatus.FAILED,
                ended_at=utcnow(),
                error="".join(traceback.format_exception_only(exc)).strip(),
            )
            blobs, outputs = ctx.kept_on_failure()  # e.g. the solver log: why it failed
            self.catalog.record_activity(failed, blobs=blobs, outputs=outputs)
            raise
        else:
            done = Activity(**common, inputs=ctx.inputs, status=ActivityStatus.SUCCEEDED, ended_at=utcnow())
            self.catalog.record_activity(done, blobs=ctx.blobs, outputs=ctx.outputs)
        finally:
            if not self.keep_workdir and not os.environ.get("BIOMECH_SIM_KEEP_WORKDIR"):
                shutil.rmtree(workdir, ignore_errors=True)
