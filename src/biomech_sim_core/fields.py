"""Measures of FEBio field data (numpy only): principal and effective (von Mises)
values of symmetric tensors.

FEBio writes symmetric tensors (`mat3fs`) as six components in the order
xx, yy, zz, xy, yz, xz; pyfebio's HDF5 keeps that order (shape (n, 6)).
"""

from __future__ import annotations

import re
from typing import Literal

import numpy as np

#: FEBio's component order of a symmetric tensor.
TENSOR_COMPONENTS = ("xx", "yy", "zz", "xy", "yz", "xz")


def tensor_matrices(tensors: np.ndarray) -> np.ndarray:
    """(n, 6) symmetric tensors in FEBio order -> (n, 3, 3)"""
    t = np.asarray(tensors, dtype=float)
    if t.ndim != 2 or t.shape[1] != 6:
        raise ValueError(f"expected symmetric tensors of shape (n, 6), got {t.shape}")
    xx, yy, zz, xy, yz, xz = t.T
    return np.stack([np.stack([xx, xy, xz], -1), np.stack([xy, yy, yz], -1), np.stack([xz, yz, zz], -1)], -2)


def principal_values(tensors: np.ndarray) -> np.ndarray:
    """(n, 6) symmetric tensors in FEBio order xx, yy, zz, xy, yz, xz ->
    (n, 3) principal values, largest first."""
    return np.linalg.eigvalsh(tensor_matrices(tensors))[:, ::-1]


def effective_values(tensors: np.ndarray, kind: Literal["stress", "strain"]) -> np.ndarray:
    """(n, 6) symmetric tensors in FEBio order -> (n,) von Mises equivalent values:
    sqrt(3/2 s:s) of the deviator for stress, sqrt(2/3 e:e) for strain (so both equal
    the axial value in uniaxial stress / isochoric uniaxial strain)."""
    m = tensor_matrices(tensors)
    dev = m - np.trace(m, axis1=-2, axis2=-1)[:, None, None] / 3.0 * np.eye(3)
    contraction = np.einsum("nij,nij->n", dev, dev)
    return np.sqrt((1.5 if kind == "stress" else 2.0 / 3.0) * contraction)


def tensor_kind(variable: str) -> Literal["stress", "strain"] | None:
    """Whether a plot variable is stress-like (incl. pressure) or strain-like, by name."""
    if "stress" in variable or "pressure" in variable:
        return "stress"
    return "strain" if "strain" in variable else None


#: Element data given at each element's own nodes: extrapolated from its integration
#: points with the shape functions. "nodal strain" is the Green-Lagrange strain.
ELEMENT_NODAL = ("nodal stress", "nodal strain")


#: Surface variables computed from the result rather than read from it
#: (`FebioResult.traction_pressure`): the contact pressure recovered from the solid's
#: stress, p = -n . sigma . n.
TRACTION_PRESSURE = "traction pressure"
DERIVED_SURFACE = (TRACTION_PRESSURE,)


def is_derived(variable: str) -> bool:
    """Surface variables computed from other plot variables (`DERIVED_SURFACE`)."""
    return variable in DERIVED_SURFACE


def is_spr(variable: str) -> bool:
    """FEBio's superconvergent patch recovery variables ("SPR stress", "SPR-P1 stress", ...)."""
    return variable.startswith(("SPR ", "SPR-"))


def is_nodal(variable: str) -> bool:
    """Element plot variables with values at nodes instead of one per element: per
    element node (`ELEMENT_NODAL`) or per node of the domain (`is_spr`)."""
    return variable in ELEMENT_NODAL or is_spr(variable)


def difference_array(
    kind: Literal["value", "diff", "rel_diff", "gamma"], metric: str, time_point: str, level: str, finer: str | None = None, unit: str = "1"
) -> str:
    """Array name in a mesh-convergence difference map (`steps.verification`), e.g.
    `value_principal_3_stress_h0_7_t2_MPa`, `rel_diff_principal_3_stress_h0_7_to_h0_5_t2`.
    Letters, digits and underscores only, so ParaView's calculator can use it."""
    parts = [kind, metric.removeprefix("rms_"), level if finer is None else f"{level}_to_{finer}", f"t{time_point}"]
    if unit != "1" and kind not in ("rel_diff", "gamma"):
        parts.append(unit)
    return re.sub(r"[^A-Za-z0-9]+", "_", "_".join(parts))
