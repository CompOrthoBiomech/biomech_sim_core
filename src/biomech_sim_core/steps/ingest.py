"""Bring external, already de-identified data into the catalog (e.g. from SimTK)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..io.imaging import describe_segmentation
from ..models import FileFormat, PhiLevel
from ..workflow import ArtifactHandle, WorkflowContext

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

    `source` documents provenance from outside our system, e.g.::

        {"name": "KneeHub", "url": "https://simtk.org/projects/kneehub", "version": "1.2",
         "method": "manual", "phi_level": "deidentified"}

    It becomes the activity's parameters, so it is queryable later. The original file name is recorded but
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


def _sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _image_suffix(path: Path) -> str | None:
    name = path.name.lower()
    for s in (".nii.gz", ".nii", ".nrrd", ".nhdr", ".mha", ".mhd"):
        if name.endswith(s):
            return s
    return None


def _stem(path: Path) -> str:
    s = _image_suffix(path)
    return path.name[: -len(s)] if s else path.name


def segmentation_from_masks(
    ctx: WorkflowContext,
    subject: str,
    directory: Path,
    compose: dict[str, str],
    labels: dict[str, int],
    source: dict[str, Any],
    out: Path,
    margin: int = 4,
) -> None:
    """Ingest a folder of single-structure masks and compose the study's segmentation
    from some of them (ADR-0022).

    1. `ingest_masks`: every file in `directory` becomes an artifact. Masks are cropped
       to their non-zero voxels, cast to uint8 and stored as gzip NRRD, after checking
       that the crop restores the source voxel for voxel; other files (e.g. a Slicer
       scene) and empty masks are stored unchanged. The parameters record each file's
       SHA-256, so the raw folder can be discarded and later re-fetched and checked
       (`maintenance discard-sources`).
    2. `compose_segmentation` uses the masks named in `compose` (structure -> file
       name) and writes them as the label values in `labels`, in ascending label order
       (a higher label wins where masks overlap), on their common voxel lattice, with
       `margin` empty voxels around the union so that structures cut by the scan's
       edge still get closed surfaces (kneemesh's examples/knee.nrrd has 4).

    The handle has "segmentation" (the composition) and every ingested file as
    "source:<file name>", so none of them is superseded.
    """
    from ..io import labelmask
    from ..models import GenericMeta

    missing = sorted(set(compose) - set(labels))
    if missing:
        raise ValueError(f"compose names structures without a label value: {missing}")
    files = sorted(p for p in directory.iterdir() if p.is_file() and not p.name.startswith("."))
    names = {p.name for p in files}
    absent = sorted(f for f in compose.values() if f not in names)
    if absent:
        raise FileNotFoundError(f"{directory}: compose names files that are not there: {absent}")
    method = source.get("method", "manual")
    phi = PhiLevel(source.get("phi_level", "deidentified"))
    subject_id = ctx.subject_id(subject)
    digests = {p.name: _sha256(p) for p in files}
    tracker = ctx.tracker()
    ingested = {}
    images = {}  # cropped masks, by file name
    with tracker.activity(
        "ingest_masks",
        "ingest",
        subject_id=subject_id,
        parameters={
            "source": source,
            "sources": digests,  # raw file name -> SHA-256 (ADR-0022)
            "conversion": "masks: cropped to the non-zero voxels, uint8 (mask = 1), gzip NRRD; checked to restore the source exactly",
        },
        code_ref=f"{__name__}:segmentation_from_masks",
    ) as act:
        for p in files:
            tags = {"source_file": p.name, "source_sha256": digests[p.name]}
            if _image_suffix(p):
                image = labelmask.read_mask(p)
                cropped = labelmask.crop_mask(image)
                if cropped is not None:
                    if not labelmask.restores_exactly(cropped, image):
                        raise RuntimeError(f"{p.name}: the cropped mask does not restore the source exactly")
                    dest = act.workdir / f"{_stem(p)}.nrrd"
                    labelmask.write_mask(cropped, dest)
                    images[p.name] = cropped
                    meta = describe_segmentation(dest, labels={1: _stem(p)}, method=method)
                    ingested[p.name] = act.produce(dest, name=_stem(p), format=FileFormat.NRRD, metadata=meta, phi_level=phi, labels=tags)
                    continue
            ingested[p.name] = act.produce(
                p,
                name=p.name,
                format=_FORMATS.get(_image_suffix(p) or "", FileFormat.OTHER),
                metadata=GenericMeta(description=f"unchanged copy of {p.name}" + (" (empty mask)" if _image_suffix(p) else "")),
                phi_level=phi,
                labels=tags,
            )
    not_masks = sorted(f"{s} ({f})" for s, f in compose.items() if f not in images)
    if not_masks:
        raise ValueError(f"compose names files that are not non-empty masks: {not_masks}")
    masks = {labels[s]: images[f] for s, f in compose.items()}
    ref = masks[min(masks)]
    offsets = {s: labelmask.lattice_offset(images[f], ref) for s, f in compose.items()}
    with tracker.activity(
        "compose_segmentation",
        "ingest",
        subject_id=subject_id,
        parameters={
            "compose": compose,
            "labels": {k: labels[k] for k in compose},
            "order": "ascending label value; higher wins on overlap",
            "margin_voxels": margin,
            # off the lowest label's voxel lattice (voxels; null: other spacing/direction): resampled, nearest neighbour
            "resampled": {s: o for s, o in offsets.items() if o is None or o > 1e-4},
        },
        code_ref=f"{__name__}:segmentation_from_masks",
    ) as act:
        for structure, file in compose.items():
            act.use(ingested[file], role=f"mask:{structure}", materialize=False)
        composed, _ = labelmask.compose(masks, margin=margin)
        dest = act.workdir / "segmentation.nrrd"
        labelmask.write_mask(composed, dest)
        meta = describe_segmentation(dest, labels={labels[k]: k for k in compose}, method=method)
        seg = act.produce(dest, name="segmentation", format=FileFormat.NRRD, metadata=meta, phi_level=phi)
    ArtifactHandle(activity_id=act.id, artifacts={"segmentation": seg} | {f"source:{n}": a for n, a in ingested.items()}).write(out)


def segmentation_inputs(spec: str | dict[str, Any]) -> list[str]:
    """Snakemake input of a subject's `segmentation`: the file, or nothing for a mask
    folder. An archived folder is immutable and may be discarded after ingest
    (ADR-0022); its parameters (folder, compose map) decide when to re-run, not its
    files' times."""
    return [spec] if isinstance(spec, str) else []


def subject_segmentation(
    ctx: WorkflowContext,
    subject: str,
    spec: str | dict[str, Any],
    labels: dict[str, int],
    source: dict[str, Any],
    out: Path,
) -> None:
    """A subject's `segmentation` from the study config: a path to one multi-label
    image (`segmentation`), or `{masks: <folder>, compose: {structure: file}, margin:
    <voxels, default 4>}` (`segmentation_from_masks`)."""
    if isinstance(spec, str):
        segmentation(ctx, subject, Path(spec), labels, source, out)
        return
    unknown = set(spec) - {"masks", "compose", "margin"}
    if unknown or "masks" not in spec:
        raise ValueError(f"segmentation: expected a path or {{masks: <folder>, compose: {{structure: file}}}}; got keys {sorted(spec)}")
    directory = Path(spec["masks"]).expanduser()
    if not directory.is_dir():
        raise FileNotFoundError(f"{directory}: mask folder not found (discarded after ingest? re-fetch it; see the study README)")
    compose = dict(spec.get("compose") or {})
    labels = {k: v for k, v in labels.items() if k in compose}
    segmentation_from_masks(ctx, subject, directory, compose, labels, source, out, margin=int(spec.get("margin", 4)))


def _zip_folder(directory: Path, dest: Path) -> None:
    """A deterministic zip of `directory` (sorted members, fixed times, deflate):
    identical bytes for identical contents."""
    import zipfile

    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in sorted(directory.rglob("*")):
            if p.is_file():
                info = zipfile.ZipInfo(p.relative_to(directory).as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                z.writestr(info, p.read_bytes())


def _member_digests(zip_path: Path) -> dict[str, str]:
    import hashlib
    import zipfile

    out = {}
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            if not info.is_dir():
                out[info.filename] = hashlib.sha256(z.read(info)).hexdigest()
    return out


def joint_mechanics(
    ctx: WorkflowContext,
    subject: str,
    source_path: Path,
    specimen: str,
    source: dict[str, Any],
    out: Path,
) -> None:
    """Ingest a simVITRO joint-mechanics export (ADR-0022): the original archive (a
    zip, or an extracted folder, zipped deterministically) kept whole, and from its
    tibiofemoral data:

    - "setup": the configuration (JSON): every `.sVprj` project's `.cfg` files parsed
      (sphere probes, landmarks, sensor transforms), the configuration folder's other
      text files, and each trial's non-time-series TDMS groups;
    - one `experiment` time series (Parquet) per processed trial file:
      `<trial>` (`*main_processed.tdms`) and `<trial> (left)` (`*_Left.tdms`, the
      physical left-knee representation).

    The parameters record every archive member's SHA-256 (`sources`), so an extracted
    copy can be checked against it and discarded (`maintenance discard-sources`)."""
    import json
    import tempfile
    import zipfile

    from ..io import simvitro
    from ..models import CoordinateFrame, ExperimentMeta, GenericMeta

    apparatus = source.get("apparatus", "simVITRO (Cleveland Clinic)")
    phi = PhiLevel(source.get("phi_level", "deidentified"))
    tracker = ctx.tracker()
    with tracker.activity(
        "ingest_joint_mechanics",
        "ingest",
        subject_id=ctx.subject_id(subject),
        parameters={"source": source, "specimen": specimen, "original_name": source_path.name},
        code_ref=f"{__name__}:joint_mechanics",
    ) as act:
        if source_path.is_dir():
            archive = act.workdir / f"{source_path.name}.zip"
            _zip_folder(source_path, archive)
        else:
            archive = source_path
        digests = _member_digests(archive)
        # parameters are fixed at the start; the member digests go in the archive's
        # metadata, which discard-sources reads (and the archive itself is the proof)
        arch = act.produce(
            archive,
            name="joint_mechanics_archive",
            format=FileFormat.OTHER,
            metadata=GenericMeta(
                description=f"{specimen} joint-mechanics export, kept whole (ADR-0022)"
                + (" - zipped from the extracted folder" if source_path.is_dir() else ""),
                extra={"members": digests, "archive_sha256": _sha256(archive)},
            ),
            phi_level=phi,
        )
        root = Path(tempfile.mkdtemp(dir=act.workdir))
        with zipfile.ZipFile(archive) as z:
            z.extractall(root)
        tf = next((p for p in root.rglob("TibiofemoralJoint") if p.is_dir()), None)
        if tf is None:
            raise FileNotFoundError(f"{source_path}: no TibiofemoralJoint folder")
        kk = tf / "KinematicsKinetics"
        setup: dict[str, Any] = {"configuration": {}, "trials": {}}
        for p in sorted((kk / "Configuration").rglob("*")):
            if p.is_file():
                rel = p.relative_to(kk / "Configuration").as_posix()
                if p.suffix.lower() == ".svprj":
                    setup["configuration"][rel] = simvitro.read_project(p)
                elif p.suffix.lower() == ".cfg":
                    setup["configuration"][rel] = simvitro.parse_cfg(p.read_text(errors="replace"))
                elif p.suffix.lower() == ".txt":
                    setup["configuration"][rel] = p.read_text(errors="replace")
        outputs = {"archive": arch}
        frame = CoordinateFrame(name="simvitro_knee_jcs", convention="anatomical")
        for trial in sorted(d for d in kk.iterdir() if d.is_dir() and d.name != "Configuration"):
            condition, flexion = simvitro.trial_condition(trial.name)
            entry: dict[str, Any] = {"condition": condition, "flexion_deg": flexion, "projects": {}, "tdms_extras": {}}
            for prj in sorted((trial / "Configuration").glob("*.sVprj")):
                entry["projects"][prj.name] = simvitro.read_project(prj)
            data = trial / "Data"
            processed = sorted(p for p in data.glob("*.tdms") if "main_processed" in p.name.lower()) if data.is_dir() else []
            for tdms in processed:  # the export spells it main_ and Main_
                left = tdms.stem.lower().endswith("_left")
                table, units, extras = simvitro.read_trial(tdms)
                entry["tdms_extras"][tdms.name] = extras
                name = f"{trial.name} (left)" if left else trial.name
                dest = act.workdir / f"{len(outputs):03d}.parquet"
                table.write_parquet(dest, compression="zstd")
                outputs[name] = act.produce(
                    dest,
                    name=name,
                    format=FileFormat.PARQUET,
                    metadata=ExperimentMeta(
                        content="time_series",
                        apparatus=apparatus,
                        specimen=specimen,
                        trial=trial.name,
                        condition=condition,
                        flexion_deg=flexion,
                        n_rows=table.height,
                        columns=units,
                        frame=frame,
                        description=("physical left-knee representation" if left else "right-knee abstraction (the rig's own)")
                        + f"; from {tdms.name}",
                    ),
                    phi_level=phi,
                    labels={"source_file": f"{trial.name}/Data/{tdms.name}"},
                )
            setup["trials"][trial.name] = entry
        dest = act.workdir / "setup.json"
        dest.write_text(json.dumps(setup, indent=1, default=str))
        outputs["setup"] = act.produce(
            dest,
            name="joint_mechanics_setup",
            format=FileFormat.JSON,
            metadata=ExperimentMeta(
                content="setup",
                apparatus=apparatus,
                specimen=specimen,
                description="tibiofemoral configuration: .sVprj/.cfg parsed (positions m, poses m and rad, "
                "roll/pitch/yaw = extrinsic x-y-z), other text files, per-trial non-time-series TDMS groups",
            ),
            phi_level=phi,
        )
    ArtifactHandle(activity_id=act.id, artifacts=outputs).write(out)
