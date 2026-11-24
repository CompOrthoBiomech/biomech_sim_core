"""Circumferential axis and arc position on a synthetic swept meniscus (biomech_sim_core.knee.meniscus)."""

from __future__ import annotations

import itertools

import numpy as np
import pytest

from biomech_sim_core.knee.meniscus import AXIS_NODES, arc_fraction, circumferential_axis, near_horns

#: VTK hex corner positions in the unit cube.
CUBE = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]])


def cube_rotations() -> list[np.ndarray]:
    """The 24 node permutations of a hex that are rotations (keep the element right-handed)."""
    perms = []
    for axes in itertools.permutations(range(3)):
        for signs in itertools.product((1, -1), repeat=3):
            r = np.zeros((3, 3))
            r[range(3), axes] = signs
            if np.linalg.det(r) < 0:
                continue
            moved = np.rint((CUBE - 0.5) @ r.T + 0.5).astype(int)
            perms.append(np.array([np.flatnonzero((CUBE == m).all(1))[0] for m in moved]))
    return perms


def swept_arc(n_c=40, n_r=4, n_z=3, radius=25.0, width=8.0, height=6.0, sweep=np.pi):
    """A half-annulus of hexes: n_c along the arc (angle 0 -> sweep), n_r radially, n_z up.
    Returns points, VTK-ordered corners, and each element's arc fraction and tangent."""
    th = np.linspace(0, sweep, n_c + 1)
    r = radius + np.linspace(-width / 2, width / 2, n_r + 1)
    z = np.linspace(0, height, n_z + 1)
    T, R, Z = np.meshgrid(th, r, z, indexing="ij")
    points = np.column_stack([(R * np.cos(T)).ravel(), (R * np.sin(T)).ravel(), Z.ravel()])
    node = np.arange(points.shape[0]).reshape(T.shape)
    corners, frac, tangent = [], [], []
    for i, j, k in itertools.product(range(n_c), range(n_r), range(n_z)):
        corners.append([node[i + a, j + b, k + c] for a, b, c in CUBE])  # local 1->2 along the arc
        mid = (th[i] + th[i + 1]) / 2
        frac.append(mid / sweep)
        tangent.append([-np.sin(mid), np.cos(mid), 0.0])
    return points, np.array(corners), np.array(frac), np.array(tangent)


def test_circumferential_axis_follows_the_sweep_whatever_the_node_order():
    points, corners, _, tangent = swept_arc()
    rng = np.random.default_rng(0)
    rots = cube_rotations()
    assert len(rots) == 24
    shuffled = np.array([c[rots[rng.integers(24)]] for c in corners])

    assert (circumferential_axis(corners) == 0).all()  # built with local 1->2 along the arc
    axis = circumferential_axis(shuffled)
    a, b = np.array(AXIS_NODES)[axis].T
    edge = points[shuffled[np.arange(len(axis)), b]] - points[shuffled[np.arange(len(axis)), a]]
    cos = np.abs(np.einsum("ij,ij->i", edge / np.linalg.norm(edge, axis=1, keepdims=True), tangent))
    assert cos.min() > 0.99  # the chosen local edge runs along the arc in every element


def test_arc_fraction_and_horn_exclusion():
    points, corners, frac, _ = swept_arc()
    rng = np.random.default_rng(1)
    rots = cube_rotations()
    shuffled = np.array([c[rots[rng.integers(24)]] for c in corners])
    s = arc_fraction(points, shuffled)
    # equal angles -> equal arc lengths at every radius; which end is 0 is arbitrary per chord
    np.testing.assert_allclose(np.minimum(s, 1 - s), np.minimum(frac, 1 - frac), atol=1e-9)

    mask = near_horns(points, shuffled, 0.1)
    assert mask.sum() == 2 * 4 * 4 * 3  # 4 of 40 sweep layers at each end, 4 x 3 elements per layer
    assert not near_horns(points, shuffled, 0.0).any()
    with pytest.raises(ValueError, match="fraction"):
        near_horns(points, shuffled, 0.5)
