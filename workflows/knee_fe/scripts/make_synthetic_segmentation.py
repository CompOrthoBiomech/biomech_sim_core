"""Write a synthetic lateral-meniscus label map for trying the workflow.

A triangular cross-section swept 270 degrees about z (same shape kneemesh's
tests use). Physical units mm, LPS.

    uv run python scripts/make_synthetic_segmentation.py data/demo001/segmentation.nrrd
"""

import math
import sys
from pathlib import Path

import SimpleITK as sitk

INNER, OUTER, HEIGHT, SWEEP = 10.0, 20.0, 8.0, 270.0


def main(out: Path) -> None:
    src = sitk.PhysicalPointImageSource()
    src.SetOutputPixelType(sitk.sitkVectorFloat64)
    src.SetSize((101, 101, 17))
    src.SetSpacing((0.5, 0.5, 1.0))
    src.SetOrigin((-25.0, -25.0, -8.0))
    pts = src.Execute()
    x, y, z = (sitk.VectorIndexSelectionCast(pts, i) for i in range(3))
    r = sitk.Sqrt(x * x + y * y)
    angle = sitk.Abs(sitk.Atan2(y, x))
    h = z + HEIGHT / 2
    rim = (r - INNER) / (OUTER - INNER)
    label = (r <= OUTER) & (h >= 0.0) & (h <= HEIGHT * rim) & (angle <= math.radians(SWEEP / 2))
    out.parent.mkdir(parents=True, exist_ok=True)
    sitk.WriteImage(sitk.Cast(label, sitk.sitkUInt8), str(out), useCompression=True)
    print(f"wrote {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "data/demo001/segmentation.nrrd"))
