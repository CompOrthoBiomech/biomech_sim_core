"""Bring external, already de-identified data into the catalog (e.g. from SimTK)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from biomech_sim_core.io.imaging import describe_segmentation
from biomech_sim_core.models import FileFormat, PhiLevel
from biomech_sim_core.workflow import ArtifactHandle, WorkflowContext

_FORMATS = {
    ".nrrd": FileFormat.NRRD,
    ".nii": FileFormat.NIFTI,
    ".nii.gz": FileFormat.NIFTI,
    ".mha": FileFormat.MHA,
}


def segmentation(
    ctx: WorkflowContext,
    subject: str,
    path: Path,
    labels: dict[str, int],
    source: dict[str, Any],
    out: Path,
) -> None:
    """Register a multilabel segmentation as primary data for `subject`.

    `source` documents provenance from outside our system, e.g.
    {"name": "KneeHub", "url": "https://simtk.org/projects/kneehub", "version": "1.2",
     "method": "manual", "phi_level": "deidentified"}. It becomes the activity's
    parameters, so it is queryable later. The original file name is recorded but
    not the full path (paths can leak names/dates and are not provenance).
    """
    suffix = "".join(path.suffixes[-2:]) if path.name.endswith(".nii.gz") else path.suffix
    tracker = ctx.tracker()
    with tracker.activity(
        "ingest_segmentation",
        "ingest",
        subject_id=ctx.subject_id(subject),
        parameters={"source": source, "original_name": path.name, "labels": labels},
        code_ref=f"{__name__}:segmentation",
    ) as act:
        meta = describe_segmentation(
            path,
            labels={value: name for name, value in labels.items()},
            method=source.get("method", "manual"),
        )
        art = act.produce(
            path,
            name="segmentation",
            format=_FORMATS.get(suffix, FileFormat.OTHER),
            metadata=meta,
            phi_level=PhiLevel(source.get("phi_level", "deidentified")),
        )
    ArtifactHandle(activity_id=act.id, artifacts={"segmentation": art}).write(out)
