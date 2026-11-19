"""Describe images/segmentations with SimpleITK (header-only reads, fast).

Canonical on-disk formats: NRRD (preferred) or NIfTI. DICOM is converted at
ingest; the original DICOM series stays in the restricted intake zone.

Requires the `imaging` extra.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from ..models import CoordinateFrame, ImageGeometry, ImageMeta, SegmentationMeta


def read_geometry(path: Path, frame: CoordinateFrame | None = None) -> ImageGeometry:
    import SimpleITK as sitk

    reader = sitk.ImageFileReader()
    reader.SetFileName(str(path))
    reader.ReadImageInformation()  # header only, no voxel data
    return ImageGeometry(
        size=tuple(reader.GetSize()),
        spacing=tuple(reader.GetSpacing()),
        origin=tuple(reader.GetOrigin()),
        direction=tuple(reader.GetDirection()),
        pixel_type=sitk.GetPixelIDValueAsString(reader.GetPixelID()),
        frame=frame or CoordinateFrame(),  # ITK reports LPS physical space
    )


def describe_image(
    path: Path, modality: Literal["CT", "MR", "US", "XR", "other"], defaced: bool = False
) -> ImageMeta:
    return ImageMeta(modality=modality, geometry=read_geometry(path), defaced=defaced)


def describe_segmentation(
    path: Path,
    labels: dict[int, str],
    method: Literal["manual", "semi_automatic", "automatic"],
) -> SegmentationMeta:
    """TODO: optionally verify that `labels` keys match the label values present
    (sitk.LabelShapeStatisticsImageFilter) and record per-label volumes."""
    return SegmentationMeta(geometry=read_geometry(path), labels=labels, method=method)
