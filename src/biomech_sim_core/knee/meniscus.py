"""Circumferential direction and arc position in structured hex meniscus meshes.

kneemesh meshes a meniscus by sweeping a hex cross-section from one horn to the other.
Topologically, following an element through opposite faces gives a *chord* (a line of
elements); the circumferential chords run horn to horn and are much longer than the
radial or vertical ones. So for every element:

* its circumferential **local axis** is the one whose chord is longest. That doesn't
  depend on how gmsh oriented the element, and needs no geometric tangent estimate
  (graph geodesics on hex meshes zig-zag too much for that);
* its **arc fraction** is the distance along its own circumferential chord from one
  chord end (a horn face) to the element's centre, as a fraction of the chord's full
  horn-to-horn length, measured between the centres of the faces the chord passes
  through.

Local axes use VTK/FEBio hex corner order (nodes 1-8 = indices 0-7)::

  0: local edge 1->2,  1: local edge 1->4,  2: local edge 1->5.

For hex20/hex27 pass the first 8 (corner) nodes.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import ArrayLike, NDArray

#: Faces 2k and 2k+1 are opposite and bound local axis k.
FACES = np.array([[0, 3, 7, 4], [1, 2, 6, 5], [0, 1, 5, 4], [3, 2, 6, 7], [0, 1, 2, 3], [4, 5, 6, 7]])
#: Local node pair (0-based) along each axis, e.g. FEBio `<fiber type="local">1,2</fiber>` for axis 0.
AXIS_NODES = ((0, 1), (0, 3), (0, 4))


def _neighbours(corners: NDArray[np.int64]) -> tuple[NDArray[np.int64], NDArray[np.int64]]:
    """(element, face) -> neighbouring element across it and the neighbour's face (-1 if none)."""
    n = len(corners)
    keys = np.sort(corners[:, FACES], axis=2).reshape(n * 6, 4)
    _, inv = np.unique(keys, axis=0, return_inverse=True)
    order = np.argsort(inv.ravel(), kind="stable")
    flat = inv.ravel()[order]
    shared = np.flatnonzero(flat[1:] == flat[:-1])
    a, b = order[shared], order[shared + 1]
    nb = np.full(n * 6, -1, dtype=np.int64)
    nbf = np.full(n * 6, -1, dtype=np.int64)
    nb[a], nbf[a], nb[b], nbf[b] = b // 6, b % 6, a // 6, a % 6
    return nb.reshape(n, 6), nbf.reshape(n, 6)


def _chords(corners: NDArray[np.int64]) -> tuple[NDArray[np.int64], list[NDArray[np.int64]]]:
    """Chord id per (element, axis), and per chord its (element, entry face, exit face)
    rows in order from one end to the other (arbitrary start for closed chords)."""
    nb, nbf = _neighbours(corners)
    cid = np.full((len(corners), 3), -1, dtype=np.int64)
    walks: list[NDArray[np.int64]] = []
    for e0 in range(len(corners)):
        for ax in range(3):
            if cid[e0, ax] >= 0:
                continue
            # `out` is the face an element is left through when walking forward; it is
            # entered through the opposite face, out ^ 1. First walk back to an end.
            e, out = e0, 2 * ax + 1
            seen = {e0}
            while (prev := nb[e, out ^ 1]) >= 0 and prev not in seen:
                out = nbf[e, out ^ 1]  # the previous element is left through its shared face
                e = prev
                seen.add(e)
            rows = []
            while True:
                cid[e, out // 2] = len(walks)
                rows.append((e, out ^ 1, out))  # (element, entry face, exit face)
                nxt, f = nb[e, out], nbf[e, out]
                if nxt < 0 or cid[nxt, f // 2] >= 0:
                    break
                e, out = nxt, f ^ 1  # entered through f, so left through its opposite
            walks.append(np.array(rows, dtype=np.int64))
    return cid, walks


def circumferential_axis(corners: ArrayLike) -> NDArray[np.int64]:
    """Local axis (0: edge 1-2, 1: edge 1-4, 2: edge 1-5) of each element's longest chord."""
    cid, walks = _chords(np.asarray(corners, dtype=np.int64))
    length = np.array([len(w) for w in walks])[cid]
    return np.argmax(length, axis=1)


def arc_fraction(points: ArrayLike, corners: ArrayLike) -> NDArray[np.float64]:
    """Position of each element's centre along its circumferential chord, 0 at one end and
    1 at the other (which horn is 0 is arbitrary)."""
    points, corners = np.asarray(points, dtype=np.float64), np.asarray(corners, dtype=np.int64)
    cid, walks = _chords(corners)
    length = np.array([len(w) for w in walks])
    circ = np.argmax(length[cid], axis=1)
    out = np.full(len(corners), np.nan)
    for chord in np.unique(cid[np.arange(len(corners)), circ]):
        w = walks[chord]
        e, f_in, f_out = w.T
        c_in = points[corners[e[:, None], FACES[f_in]]].mean(1)
        c_out = points[corners[e[:, None], FACES[f_out]]].mean(1)
        seg = np.linalg.norm(c_out - c_in, axis=1)
        out[e] = (np.cumsum(seg) - seg / 2) / seg.sum()
    return out


def near_horns(points: ArrayLike, corners: ArrayLike, fraction: float) -> NDArray[np.bool_]:
    """Elements within `fraction` of the horn-to-horn arc length of either horn end."""
    if not 0 <= fraction < 0.5:
        raise ValueError(f"fraction must be in [0, 0.5), got {fraction}")
    s = arc_fraction(points, corners)
    return (s < fraction) | (s > 1 - fraction)
