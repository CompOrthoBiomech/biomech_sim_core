"""Binary label masks: crop to the label, store as uint8, prove it lossless (ADR-0022).

Archived segmentations often hold one structure per file, as int16 on the full image
grid: almost all empty space at 2 bytes a voxel. `crop_mask` keeps the mask's bounding
box with its physical position (the origin moves, spacing and direction stay), as uint8
with the mask as 1. `restores_exactly` checks that the crop, put back on the source grid,
equals the source mask voxel for voxel. `compose` writes several masks into one label
map, resampling (nearest neighbour) only masks that are off the first mask's
voxel lattice.

Requires the `imaging` extra.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

import numpy as np
import SimpleITK as sitk


class NotABinaryMask(ValueError):
    """The image holds more than one non-zero value: not a single-structure mask."""


def read_mask(path: Path) -> sitk.Image:
    return sitk.ReadImage(str(path))


def crop_mask(image: sitk.Image) -> sitk.Image | None:
    """The mask cropped to its non-zero voxels, as uint8 (1 = mask); None if empty.
    Raises NotABinaryMask if it has more than one non-zero value."""
    a = sitk.GetArrayViewFromImage(image)  # z, y, x
    values = np.unique(a)
    nonzero = values[values != 0]
    if len(nonzero) > 1:
        raise NotABinaryMask(f"{len(nonzero)} non-zero values ({nonzero[:5].tolist()}...): not a single-structure mask")
    if len(nonzero) == 0:
        return None
    idx = np.argwhere(a)
    lo, hi = idx.min(0), idx.max(0) + 1  # z, y, x
    cropped = (a[lo[0] : hi[0], lo[1] : hi[1], lo[2] : hi[2]] != 0).astype(np.uint8)
    out = sitk.GetImageFromArray(cropped)
    out.SetSpacing(image.GetSpacing())
    out.SetDirection(image.GetDirection())
    out.SetOrigin(image.TransformIndexToPhysicalPoint([int(lo[2]), int(lo[1]), int(lo[0])]))
    return out


def restores_exactly(cropped: sitk.Image, source: sitk.Image) -> bool:
    """True if `cropped`, put back on `source`'s grid, equals `source != 0` everywhere.
    Index-exact: the crop's origin must land on a source voxel (it does, by construction)."""
    if cropped.GetSpacing() != source.GetSpacing() or cropped.GetDirection() != source.GetDirection():
        return False
    start = source.TransformPhysicalPointToIndex(cropped.GetOrigin())
    if not np.allclose(source.TransformIndexToPhysicalPoint(start), cropped.GetOrigin(), atol=1e-6 * max(source.GetSpacing())):
        return False
    full = np.zeros(sitk.GetArrayViewFromImage(source).shape, np.uint8)
    c = sitk.GetArrayViewFromImage(cropped)
    z, y, x = start[2], start[1], start[0]
    if min(x, y, z) < 0 or z + c.shape[0] > full.shape[0] or y + c.shape[1] > full.shape[1] or x + c.shape[2] > full.shape[2]:
        return False
    full[z : z + c.shape[0], y : y + c.shape[1], x : x + c.shape[2]] = c
    return bool(np.array_equal(full, sitk.GetArrayViewFromImage(source) != 0))


def write_mask(image: sitk.Image, path: Path) -> None:
    """gzip NRRD (or whatever the suffix says), compressed."""
    sitk.WriteImage(image, str(path), useCompression=True)


def _on_lattice(mask: sitk.Image, ref: sitk.Image) -> sitk.Image:
    """`mask` on `ref`'s voxel lattice (nearest neighbour), over the lattice voxels its
    extent covers."""
    corners = [mask.TransformIndexToPhysicalPoint([i * (n - 1) for i, n in zip(c, mask.GetSize(), strict=True)]) for c in np.ndindex(2, 2, 2)]
    cont = np.array([ref.TransformPhysicalPointToContinuousIndex(p) for p in corners])
    lo, hi = np.floor(cont.min(0) - 0.5).astype(int), np.ceil(cont.max(0) + 0.5).astype(int)
    grid = sitk.Image([int(n) for n in hi - lo + 1], sitk.sitkUInt8)
    grid.SetSpacing(ref.GetSpacing())
    grid.SetDirection(ref.GetDirection())
    grid.SetOrigin(ref.TransformIndexToPhysicalPoint([int(i) for i in lo]))
    return sitk.Resample(sitk.Cast(mask != 0, sitk.sitkUInt8), grid, sitk.Transform(), sitk.sitkNearestNeighbor, 0)


def lattice_offset(mask: sitk.Image, ref: sitk.Image) -> float | None:
    """How far `mask`'s voxels are from `ref`'s lattice, in voxels (largest of the three
    axes); None if spacing or direction differ."""
    if not (np.allclose(mask.GetSpacing(), ref.GetSpacing()) and np.allclose(mask.GetDirection(), ref.GetDirection())):
        return None
    cont = np.array(ref.TransformPhysicalPointToContinuousIndex(mask.GetOrigin()))
    return float(np.abs(cont - np.round(cont)).max())


def compose(masks: Mapping[int, sitk.Image], margin: int = 0) -> tuple[sitk.Image, dict[int, float | None]]:
    """One uint8 label map from `{label value: mask}`, and the labels that had to be
    resampled ({label: lattice offset in voxels, None if the spacing or direction
    differed}).

    Masks are written in ascending label order, so where they overlap the higher
    label wins. The grid is the lowest label's mask's lattice (spacing, direction,
    voxel positions), extended to the union of all masks plus `margin` voxels. Masks
    on that lattice are copied voxel for voxel; others are resampled onto it with
    nearest neighbour."""
    if not masks:
        raise ValueError("no masks to compose")
    if any(not 0 < v < 256 for v in masks):
        raise ValueError(f"label values must be 1-255 (uint8): {sorted(masks)}")
    values = sorted(masks)
    ref = masks[values[0]]
    spacing, direction = ref.GetSpacing(), ref.GetDirection()
    resampled: dict[int, float | None] = {}
    placed: dict[int, sitk.Image] = {}
    starts, ends = [], []
    for v in values:
        m = masks[v]
        offset = lattice_offset(m, ref)
        if offset is None or offset > 1e-4:
            resampled[v] = offset
            m = _on_lattice(m, ref)
        placed[v] = m
        s = np.round(ref.TransformPhysicalPointToContinuousIndex(m.GetOrigin())).astype(int)
        starts.append(s)
        ends.append(s + np.array(m.GetSize()))
    lo = np.min(starts, 0) - margin
    hi = np.max(ends, 0) + margin
    size = hi - lo  # x, y, z
    out = np.zeros(size[::-1], np.uint8)
    for v, s in zip(values, starts, strict=True):
        a = sitk.GetArrayViewFromImage(placed[v]) != 0
        o = s - lo
        view = out[o[2] : o[2] + a.shape[0], o[1] : o[1] + a.shape[1], o[0] : o[0] + a.shape[2]]
        view[a] = v
    img = sitk.GetImageFromArray(out)
    img.SetSpacing(spacing)
    img.SetDirection(direction)
    img.SetOrigin(ref.TransformContinuousIndexToPhysicalPoint([float(i) for i in lo]))
    return img, resampled


def label_counts(image: sitk.Image, values: Sequence[int]) -> dict[int, int]:
    a = sitk.GetArrayViewFromImage(image)
    return {int(v): int((a == v).sum()) for v in values}
