"""Measures of FEBio field data (numpy only): principal and effective (von Mises)
values of symmetric tensors.

FEBio writes symmetric tensors (`mat3fs`) as six components in the order
xx, yy, zz, xy, yz, xz; pyfebio's HDF5 keeps that order (shape (n, 6)).
"""

from __future__ import annotations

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
