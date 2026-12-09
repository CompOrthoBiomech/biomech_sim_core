"""Lossless ingest of archived sources (ADR-0022): label masks, simVITRO exports, and
discarding the local copies."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

import numpy as np
import polars as pl
import pytest
import SimpleITK as sitk

from biomech_sim_core.catalog import InMemoryCatalog
from biomech_sim_core.catalog.spool import ingest_spool
from biomech_sim_core.io import labelmask, simvitro
from biomech_sim_core.maintenance import ingested_digests
from biomech_sim_core.models import ExperimentMeta, FileFormat, GenericMeta, SegmentationMeta
from biomech_sim_core.steps import ingest
from biomech_sim_core.storage.local import LocalBlobStore
from biomech_sim_core.workflow import RUN_ID_ENV, ArtifactHandle, WorkflowContext

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def ctx(tmp_path, monkeypatch) -> WorkflowContext:
    monkeypatch.delenv(RUN_ID_ENV, raising=False)
    storage = {k: str(tmp_path / k) for k in ("blob_root", "spool_dir", "delta_root", "scratch_root")}
    return WorkflowContext.from_config({"study": {"slug": "sources_test", "title": "t"}, "storage": storage}, workflow_name="t", repo=tmp_path)


def _catalog(ctx: WorkflowContext) -> InMemoryCatalog:
    cat = InMemoryCatalog()
    ingest_spool(ctx.storage.spool_dir, cat, move=False)
    return cat


def _grid(size=(20, 16, 12), origin=(10.0, -5.0, 3.0), spacing=(0.5, 0.5, 1.0), pixel=sitk.sitkInt16) -> sitk.Image:
    img = sitk.Image(list(size), pixel)
    img.SetOrigin(origin)
    img.SetSpacing(spacing)
    img.SetDirection((0, 0, -1, 1, 0, 0, 0, -1, 0))  # oblique axes, like a sagittal MRI
    return img


def _mask(box: tuple[slice, slice, slice], value: int = 1, **grid) -> sitk.Image:
    img = _grid(**grid)
    a = sitk.GetArrayFromImage(img)
    a[box] = value
    out = sitk.GetImageFromArray(a)
    out.CopyInformation(img)
    return out


# --- label masks ------------------------------------------------------------------


def test_crop_mask_keeps_physical_position_and_restores_exactly():
    src = _mask((slice(2, 5), slice(3, 9), slice(4, 7)), value=255)
    cropped = labelmask.crop_mask(src)
    assert cropped is not None
    assert cropped.GetSize() == (3, 6, 3)  # x, y, z
    assert cropped.GetPixelID() == sitk.sitkUInt8 and set(np.unique(sitk.GetArrayViewFromImage(cropped))) == {1}
    # the first kept voxel is at the same physical point as in the source
    assert np.allclose(cropped.GetOrigin(), src.TransformIndexToPhysicalPoint([4, 3, 2]))
    assert labelmask.restores_exactly(cropped, src)
    shifted = sitk.Image(cropped)
    shifted.SetOrigin(src.TransformIndexToPhysicalPoint([5, 3, 2]))
    assert not labelmask.restores_exactly(shifted, src)


def test_crop_mask_refuses_label_maps_and_returns_none_when_empty():
    two = _mask((slice(2, 5), slice(3, 9), slice(4, 7)))
    a = sitk.GetArrayFromImage(two)
    a[0, 0, 0] = 2
    multi = sitk.GetImageFromArray(a)
    multi.CopyInformation(two)
    with pytest.raises(labelmask.NotABinaryMask):
        labelmask.crop_mask(multi)
    assert labelmask.crop_mask(_grid()) is None


def test_compose_writes_higher_labels_last_and_resamples_off_lattice_masks():
    bone = labelmask.crop_mask(_mask((slice(2, 8), slice(2, 10), slice(2, 12))))
    cartilage = labelmask.crop_mask(_mask((slice(6, 10), slice(4, 8), slice(4, 10))))
    # a mask on a lattice shifted by a third of a voxel along x
    off = labelmask.crop_mask(_mask((slice(1, 3), slice(12, 14), slice(14, 16)), origin=(10.0, -5.0 + 0.5 / 3, 3.0)))
    assert bone is not None and cartilage is not None and off is not None
    composed, resampled = labelmask.compose({1: bone, 9: cartilage, 4: off})
    assert set(resampled) == {4} and resampled[4] == pytest.approx(1 / 3, abs=1e-6)
    a = sitk.GetArrayViewFromImage(composed)
    counts = labelmask.label_counts(composed, [1, 4, 9])
    assert counts[9] == 4 * 4 * 6  # cartilage complete: it wins where it overlaps bone
    assert counts[1] == 6 * 8 * 10 - 2 * 4 * 6  # bone minus the overlap
    assert counts[4] == 2 * 2 * 2
    # positions: the bone's first voxel is where it was in the source grid
    src = _grid()
    idx = composed.TransformPhysicalPointToIndex(src.TransformIndexToPhysicalPoint([2, 2, 2]))
    assert a[idx[2], idx[1], idx[0]] == 1


# --- segmentation from a mask folder -----------------------------------------------


def _mask_folder(tmp_path: Path) -> Path:
    d = tmp_path / "masks"
    d.mkdir()
    sitk.WriteImage(_mask((slice(2, 8), slice(2, 10), slice(2, 12))), str(d / "FMB_AGS.nii"))
    sitk.WriteImage(_mask((slice(6, 10), slice(4, 8), slice(4, 10))), str(d / "FMC_AGS.nii"))
    sitk.WriteImage(_mask((slice(1, 4), slice(1, 4), slice(1, 4)), value=7), str(d / "FMB_EMK.nii"))  # another segmenter
    sitk.WriteImage(_grid(), str(d / "empty.nii"))
    (d / "scene.mrml").write_text("<MRML/>")
    return d


def test_segmentation_from_masks_ingests_every_file_and_composes(ctx, tmp_path):
    d = _mask_folder(tmp_path)
    out = tmp_path / "handles" / "seg.json"
    spec = {"masks": str(d), "compose": {"femur": "FMB_AGS.nii", "femoral_cartilage": "FMC_AGS.nii"}}
    assert ingest.segmentation_inputs(spec) == []  # archived folder: params decide re-runs
    ingest.subject_segmentation(ctx, "s1", spec, {"femur": 1, "tibia": 2, "femoral_cartilage": 9}, {"name": "t"}, out)
    handle = ArtifactHandle.read(out)
    assert set(handle.artifacts) == {"segmentation"} | {
        f"source:{n}" for n in ("FMB_AGS.nii", "FMC_AGS.nii", "FMB_EMK.nii", "empty.nii", "scene.mrml")
    }
    seg = handle.one("segmentation")
    assert isinstance(seg.metadata, SegmentationMeta) and seg.metadata.labels == {1: "femur", 9: "femoral_cartilage"}
    mask = handle.one("source:FMB_EMK.nii")
    assert mask.format is FileFormat.NRRD and mask.suffix == ".nrrd"
    assert isinstance(mask.metadata, SegmentationMeta) and mask.metadata.geometry.pixel_type == "8-bit unsigned integer"
    assert handle.one("source:empty.nii").format is FileFormat.NIFTI  # empty: kept unchanged
    cat = _catalog(ctx)
    assert mask.generated_by is not None and seg.generated_by is not None
    sources = cat.get_activity(mask.generated_by).parameters["sources"]
    assert isinstance(sources, dict)
    assert set(sources) == {p.name for p in d.iterdir()}
    assert sources["scene.mrml"] == ingest._sha256(d / "scene.mrml")
    compose_act = cat.get_activity(seg.generated_by)
    assert {u.role for u in compose_act.inputs} == {"mask:femur", "mask:femoral_cartilage"}
    assert compose_act.parameters["resampled"] == {}
    # the composed label map, put back on the source grid, is the masks written in label order
    store = LocalBlobStore(ctx.storage.blob_root)
    composed = sitk.ReadImage(str(store.local_path(seg.digest)), imageIO="NrrdImageIO")
    assert composed.GetPixelID() == sitk.sitkUInt8
    assert labelmask.label_counts(composed, [1, 9]) == {1: 6 * 8 * 10 - 2 * 4 * 6, 9: 4 * 4 * 6}


def test_segmentation_from_masks_refuses_unknown_files_and_structures(ctx, tmp_path):
    d = _mask_folder(tmp_path)
    out = tmp_path / "seg.json"
    with pytest.raises(FileNotFoundError, match="not there"):
        ingest.subject_segmentation(ctx, "s1", {"masks": str(d), "compose": {"femur": "nope.nii"}}, {"femur": 1}, {}, out)
    with pytest.raises(ValueError, match="without a label value"):
        ingest.segmentation_from_masks(ctx, "s1", d, {"patella": "FMB_AGS.nii"}, {"femur": 1}, {}, out)
    with pytest.raises(ValueError, match="expected a path"):
        ingest.subject_segmentation(ctx, "s1", {"folder": str(d)}, {"femur": 1}, {}, out)


# --- simVITRO ---------------------------------------------------------------------

CFG = """[Attributes]
Version = "1.0"

[MRI Fiducial Sphere Positions]
Description = "Femur 1-Ant 2-Med 3-Lat."
Notes = "spans
two lines"
Collected Points Rigid Body 1 (m) = "<size(s)=2 3> 0.1 0.2 0.3 0.4 0.5 0.6"
Channel Units Scale Factor = "<size(s)=3> 1.0 1.0 1.0"
Collected Points Rigid Body 2 (m) = "<size(s)=0 3> "
Rigid Body 1 Name = "Femur MRI Spheres"
"""


def test_parse_cfg_reads_sections_arrays_and_multiline_values():
    cfg = simvitro.parse_cfg(CFG)
    sec = cfg["MRI Fiducial Sphere Positions"]
    assert sec["Collected Points Rigid Body 1 (m)"] == [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]
    assert sec["Channel Units Scale Factor"] == [1.0, 1.0, 1.0]
    assert sec["Collected Points Rigid Body 2 (m)"] == []
    assert sec["Notes"] == "spans\ntwo lines"
    assert sec["Rigid Body 1 Name"] == "Femur MRI Spheres"
    assert cfg["Attributes"]["Version"] == "1.0"


def test_trial_condition():
    assert simvitro.trial_condition("014_AllLaxity 90deg") == ("laxity", 90.0)
    assert simvitro.trial_condition("010_CombinedLoads 30deg") == ("combined_loads", 30.0)
    assert simvitro.trial_condition("002_passive flexion_0-90") == ("passive_flexion", None)
    assert simvitro.trial_condition("004_preconditioning") == ("preconditioning", None)


def _tdms(path: Path, n: int = 5) -> None:
    from nptdms import ChannelObject, TdmsWriter

    props = {"unit_string": "mm", "wf_increment": 0.02, "wf_start_offset": 0.0}
    with TdmsWriter(str(path)) as w:
        w.write_segment(
            [
                ChannelObject("State.Knee JCS", "Knee JCS Medial", np.arange(n, dtype=float), properties=props),
                ChannelObject("State.Knee JCS", "Knee JCS Flexion", np.linspace(0, 90, n), properties=props | {"unit_string": "deg"}),
                ChannelObject("Kinematics.Nominal JCS Position", "Untitled", np.arange(6, dtype=float)),
            ]
        )


def test_read_trial_keeps_every_time_series_channel_exactly(tmp_path):
    _tdms(tmp_path / "t.tdms")
    table, units, extras = simvitro.read_trial(tmp_path / "t.tdms")
    assert table.columns == ["time", "State.Knee JCS/Knee JCS Medial", "State.Knee JCS/Knee JCS Flexion"]
    assert table["time"].to_list() == pytest.approx([0, 0.02, 0.04, 0.06, 0.08])
    assert table["State.Knee JCS/Knee JCS Flexion"].to_list() == np.linspace(0, 90, 5).tolist()
    assert units == {"time": "s", "State.Knee JCS/Knee JCS Medial": "mm", "State.Knee JCS/Knee JCS Flexion": "deg"}
    assert extras["Kinematics.Nominal JCS Position/Untitled"] == list(range(6))


def _export(tmp_path: Path) -> Path:
    root = tmp_path / "joint_mechanics"
    cfgdir = root / "TibiofemoralJoint/KinematicsKinetics/Configuration"
    cfgdir.mkdir(parents=True)
    with zipfile.ZipFile(cfgdir / "oks_TF Project.sVprj", "w") as z:
        z.writestr("State.cfg", CFG)
    (cfgdir / "ReadMe_Notes.txt").write_text("MRI Spheres")
    data = root / "TibiofemoralJoint/KinematicsKinetics/014_AllLaxity 90deg/Data"
    data.mkdir(parents=True)
    _tdms(data / "014_AllLaxity 90deg_main_processed.tdms")
    _tdms(data / "014_AllLaxity 90deg_Main_processed_Left.tdms")  # the export capitalises some
    (data / "014_AllLaxity 90deg_Main.tdms").write_bytes(b"raw, not converted")
    (root / "PatellofemoralJoint").mkdir()
    (root / "PatellofemoralJoint/pressure.csv").write_text("1,2")
    (root / "readme.txt").write_text("export")
    return root


def test_joint_mechanics_keeps_the_archive_and_converts_trials(ctx, tmp_path):
    root = _export(tmp_path)
    out = tmp_path / "handles" / "jm.json"
    ingest.joint_mechanics(ctx, "s1", root, "oks003", {"name": "Open Knee(s)"}, out)
    handle = ArtifactHandle.read(out)
    assert set(handle.artifacts) == {"archive", "setup", "014_AllLaxity 90deg", "014_AllLaxity 90deg (left)"}
    trial = handle.one("014_AllLaxity 90deg (left)")
    assert isinstance(trial.metadata, ExperimentMeta) and trial.metadata.content == "time_series"
    assert (trial.metadata.condition, trial.metadata.flexion_deg, trial.metadata.n_rows) == ("laxity", 90.0, 5)
    assert trial.metadata.columns["State.Knee JCS/Knee JCS Flexion"] == "deg"
    archive = handle.one("archive").metadata
    assert isinstance(archive, GenericMeta)
    members = archive.extra["members"]
    assert isinstance(members, dict)
    assert members["TibiofemoralJoint/KinematicsKinetics/014_AllLaxity 90deg/Data/014_AllLaxity 90deg_Main.tdms"] == ingest._sha256(
        root / "TibiofemoralJoint/KinematicsKinetics/014_AllLaxity 90deg/Data/014_AllLaxity 90deg_Main.tdms"
    )
    assert len(members) == 7  # every file, including the ones not converted
    store = LocalBlobStore(ctx.storage.blob_root)
    table = pl.read_parquet(store.local_path(trial.digest))
    assert table["State.Knee JCS/Knee JCS Flexion"].to_list() == np.linspace(0, 90, 5).tolist()
    import json

    setup = json.loads(store.local_path(handle.one("setup").digest).read_text())
    sphere = setup["configuration"]["oks_TF Project.sVprj"]["State.cfg"]["MRI Fiducial Sphere Positions"]
    assert sphere["Collected Points Rigid Body 1 (m)"][1] == [0.4, 0.5, 0.6]
    assert setup["trials"]["014_AllLaxity 90deg"]["condition"] == "laxity"


def test_zipping_a_folder_is_deterministic(tmp_path):
    root = _export(tmp_path)
    ingest._zip_folder(root, tmp_path / "a.zip")
    ingest._zip_folder(root, tmp_path / "b.zip")
    assert (tmp_path / "a.zip").read_bytes() == (tmp_path / "b.zip").read_bytes()


# --- discarding local copies -------------------------------------------------------


def test_ingested_digests_cover_mask_sources_and_archive_members(ctx, tmp_path):
    d = _mask_folder(tmp_path)
    ingest.subject_segmentation(ctx, "s1", {"masks": str(d), "compose": {"femur": "FMB_AGS.nii"}}, {"femur": 1}, {}, tmp_path / "s.json")
    root = _export(tmp_path)
    ingest.joint_mechanics(ctx, "s1", root, "oks003", {}, tmp_path / "j.json")
    cat = _catalog(ctx)
    store = LocalBlobStore(ctx.storage.blob_root)
    assert ingested_digests(cat, store) == {}  # not a record run: no workflow run at all
    kept = ingested_digests(cat, store, allow_drafts=True)
    for p in [*d.iterdir(), *(q for q in root.rglob("*") if q.is_file())]:
        assert ingest._sha256(p) in kept, p
    # a missing blob: that ingest no longer holds its sources
    mask = ArtifactHandle.read(tmp_path / "s.json").one("source:FMB_AGS.nii")
    store.local_path(mask.digest).unlink()
    kept = ingested_digests(cat, store, allow_drafts=True)
    assert ingest._sha256(d / "FMB_AGS.nii") not in kept
    assert ingest._sha256(root / "readme.txt") in kept


# --- models and schema stay in sync (CLAUDE.md invariant 7) -----------------------------


def test_artifact_kinds_match_the_schema_enum():
    from typing import get_args

    from biomech_sim_core.models.artifact import ArtifactMetadata

    union = get_args(ArtifactMetadata)[0]
    kinds = {get_args(m.model_fields["kind"].annotation)[0] for m in get_args(union)}
    sql = (ROOT / "src/biomech_sim_core/catalog/schema.sql").read_text()
    enum = re.search(r"CREATE TYPE artifact_kind\s+AS ENUM \(([^)]*)\)", sql)
    assert enum is not None
    assert kinds == set(re.findall(r"'(\w+)'", enum.group(1)))
