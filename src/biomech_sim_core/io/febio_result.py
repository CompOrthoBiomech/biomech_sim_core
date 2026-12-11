"""Read a pyfebio HDF5 result (FEBio .xplt converted by `pyfebio.xplt.to_hdf5`) lazily,
and build VTK objects from it in memory for viewing (ADR-0010). Requires the `mesh`
extra.

`FebioResult` (numpy, h5py) parses the mesh once and reads field data only when asked,
one dataset at a time, so a large result opens quickly and only what is shown is read.
`FebioScene` (VTK) turns it into one block per domain (`vtkUnstructuredGrid`) and per
surface (`vtkPolyData`); every block shares one `vtkPoints`, so a new state only
replaces the points (deformed shape) and the shown arrays.

Layout read (pyfebio):

* `meshes/0/nodes` (id, x, y, z); `meshes/0/domains/<name>` (element id + 0-based
  nodes; attrs `etype`, `id`); unnamed (shell) domains are `domain<id>` and are named
  here after the element set with the same id (e.g. `femur`);
* `meshes/0/surfaces/<name>` (facet id, node count, 0-based nodes);
* `states/<n>` (attr `time`) with `node_data/<var>/<set>` (all nodes),
  `element_data/<var>/<domain>` and `surface_data/<var>/<surface>`.

Per-interface surface copies (`<surface>@<other surface>`, see the knee_contact model
definition) are merged into one block per surface: each variable is the facet-wise
sum over the copies (each facet is in contact with one interface at a time), and each
copy is also kept as `<variable>@<other surface>`.

Nodal element variables (`fields.is_nodal`) are turned into one value per node of each
domain by `Domain.to_nodes`; a node shared by two domains has a value in each. The file
does not give their layout; it was established on FEBio 4.13 results:

* `nodal stress`, `nodal strain`: one value per element node, element by element, in
  FEBio's node order (equal to 1e-6 to the integration-point strains extrapolated with
  the shape functions). Averaged over the domain's elements at each node.
* SPR variables: one value per domain node, in the order the domain's elements first use
  them (by correlation with the centroid values).

Quadratic surfaces are drawn with their corner nodes only.

Derived surface variable "traction pressure" (`fields.TRACTION_PRESSURE`,
`FebioResult.traction_pressure`): the contact pressure recovered from the stress of the
solid under each facet, p = -n . sigma . n, with sigma the Cauchy "stress" of the
element the facet belongs to (one value per element) and n the facet's outward normal in
the deformed configuration. It is the normal traction the solid carries, so it holds
with or without friction; for frictionless contact the tangential part of sigma n is
zero, which `traction_pressure(..., tangential=True)` reports as a check. It is set on
the facets FEBio reports in contact ("contact pressure" nonzero on any interface's copy)
and zero elsewhere, so it needs both "stress" and "contact pressure" plotted. Unlike the
contact pressure, which comes from the gap and the augmented Lagrange multipliers, it
does not depend on how the contact algorithm smooths its multipliers: knee_contact
2026-12-11, h0_7, sliding-elastic smooth_aug 1 vs 0 changed it by 1-4% RMS on the
cartilage surfaces, the contact pressure by 9-15%; with smooth_aug 1 the two agree
within 3-6% and carry the same force (1%). It is an element average, so it stands for
the outer element layer, not the surface itself, and cannot resolve a pressure gradient
finer than an element; on fibre-reinforced menisci it was much less consistent (7-12%).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, Literal, Self

import h5py
import numpy as np

if TYPE_CHECKING:
    import vtk

from ..fields import (
    TENSOR_COMPONENTS,
    TRACTION_PRESSURE,
    effective_values,
    is_derived,
    is_nodal,
    is_spr,
    principal_values,
    tensor_kind,
    tensor_matrices,
)

Location = Literal["node", "element", "surface"]

#: FEBio plot element type (PLT_ELEM_*) -> (name, VTK cell type, nodes per element).
_ETYPE = {
    0: ("hex8", 12, 8),
    2: ("tet4", 10, 4),
    3: ("quad4", 9, 4),
    4: ("tri3", 5, 3),
    5: ("line2", 3, 2),  # discrete elements (springs, ligament fibres)
    6: ("hex20", 25, 20),
    7: ("tet10", 24, 10),
    9: ("hex27", 29, 27),
    10: ("tri6", 22, 6),
    11: ("quad8", 23, 8),
    12: ("quad9", 28, 9),
}
#: VTK node order from FEBio's, where they differ: vtk = febio[:, perm]. FEBio's hex27
#: swaps the face-centre nodes 20-23 relative to VTK (inverse of the model
#: definition's _TO_FEBIO).
_FROM_FEBIO = {"hex27": np.argsort([*range(20), 22, 21, 23, 20, 24, 25, 26])}

#: Corner-node faces of solid elements (VTK corner order; quadratic elements start with
#: their corners), for finding the element a surface facet belongs to.
_FACES = {
    "hex": ((0, 1, 2, 3), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)),
    "tet": ((0, 1, 2), (0, 1, 3), (1, 2, 3), (0, 2, 3)),
}


def _owners(connectivity: np.ndarray, faces: tuple[tuple[int, ...], ...], facets: np.ndarray) -> np.ndarray:
    """The element each facet is a face of (-1: none), by its corner nodes."""
    k = facets.shape[1]
    candidates = np.sort(np.concatenate([connectivity[:, f] for f in faces if len(f) == k]), axis=1)
    if not len(candidates):
        return np.full(len(facets), -1)
    _, inverse = np.unique(np.vstack([candidates, np.sort(facets, axis=1)]), axis=0, return_inverse=True)
    inverse = inverse.ravel()
    first = np.full(inverse.max() + 1, -1)
    m = len(candidates)
    first[inverse[:m][::-1]] = np.arange(m)[::-1]
    hit = first[inverse[m:]]
    return np.where(hit >= 0, hit % len(connectivity), -1)


#: Measures offered per data shape (number of components).
TENSOR_MEASURES = ("effective", "principal_1", "principal_2", "principal_3", *TENSOR_COMPONENTS)
VECTOR_MEASURES = ("magnitude", "x", "y", "z")


@dataclass(frozen=True)
class Domain:
    name: str
    element_type: str
    vtk_type: int
    connectivity: np.ndarray  # (n_elements, nodes per element), 0-based, VTK node order
    dataset: str  # name in the result (element_data keys)
    rigid_or_shell: bool

    @cached_property
    def febio_connectivity(self) -> np.ndarray:
        """`connectivity` in FEBio's node order."""
        perm = _FROM_FEBIO.get(self.element_type)
        return self.connectivity if perm is None else self.connectivity[:, np.argsort(perm)]

    @cached_property
    def nodes(self) -> np.ndarray:
        """The domain's nodes (0-based), as first used by its elements (SPR data's order)."""
        flat = self.febio_connectivity.ravel()
        return flat[np.sort(np.unique(flat, return_index=True)[1])]

    def to_nodes(self, variable: str, values: np.ndarray, n_points: int) -> np.ndarray:
        """A nodal variable's data on this domain -> (n_points, k) over all nodes of the
        mesh, 0 outside the domain."""
        v = np.asarray(values, dtype=float).reshape(len(values), -1)
        ids = self.nodes if is_spr(variable) else self.febio_connectivity.ravel()
        if len(v) != len(ids):
            raise ValueError(f"{variable!r} on {self.name!r}: {len(v)} values, expected {len(ids)}")
        count = np.maximum(np.bincount(ids, minlength=n_points), 1)
        return np.column_stack([np.bincount(ids, weights=c, minlength=n_points) / count for c in v.T])


@dataclass(frozen=True)
class Surface:
    name: str  # the surface (copies merged)
    facets: np.ndarray  # (n_facets, 3 or 4) corner nodes, 0-based
    copies: dict[str, str] = field(default_factory=dict)  # dataset name -> other surface ("" = not a copy)


@dataclass(frozen=True)
class Variable:
    name: str
    location: Location
    components: int

    @property
    def measures(self) -> tuple[str, ...]:
        if self.components == 6:
            return TENSOR_MEASURES if tensor_kind(self.name) else TENSOR_MEASURES[1:]
        if self.components == 3:
            return VECTOR_MEASURES
        return ("value",) if self.components == 1 else tuple(str(i) for i in range(self.components))


def measure(data: np.ndarray, variable: str, how: str) -> np.ndarray:
    """(n, k) field data -> (n,) by measure `how` (see `Variable.measures`)."""
    d = np.asarray(data, dtype=float).reshape(len(data), -1)
    k = d.shape[1]
    if k == 6:
        if how == "effective":
            kind = tensor_kind(variable)
            if kind is None:
                raise ValueError(f"effective value of {variable!r}: needs a stress or strain variable")
            return effective_values(d, kind)
        if how.startswith("principal_"):
            return principal_values(d)[:, int(how[-1]) - 1]
        return d[:, TENSOR_COMPONENTS.index(how)]
    if k == 3:
        return np.linalg.norm(d, axis=1) if how == "magnitude" else d[:, "xyz".index(how)]
    if k == 1 and how == "value":
        return d[:, 0]
    return d[:, int(how)]


class FebioResult:
    """A pyfebio HDF5 result, open for reading. Use as a context manager or `close()`.

    `source` is a path or a seekable binary file object, e.g. `BlobStore.open(digest)`
    on a mounted share or over HTTP range requests (ADR-0014). The file object is
    closed with the result. pyfebio's datasets are contiguous, so each (state,
    variable) read is one byte range."""

    def __init__(self, source: Path | str | BinaryIO) -> None:
        self._file: BinaryIO | None = None
        if isinstance(source, (str, Path)):
            self.path = Path(source)
            self._h5 = h5py.File(self.path, "r")
        else:
            self._file = source
            self.path = Path(str(getattr(source, "name", "<file object>")))
            self._h5 = h5py.File(source, "r")
        try:
            self._parse()
        except Exception:
            self.close()
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._h5.close()
        if self._file is not None:
            self._file.close()

    def _group(self, path: str) -> h5py.Group:
        g = self._h5.get(path)
        if not isinstance(g, h5py.Group):
            raise KeyError(f"{self.path.name}: no group {path!r} (not a pyfebio HDF5 result?)")
        return g

    def _parse(self) -> None:
        mesh = self._group("meshes/0")
        nodes = np.asarray(mesh["nodes"])
        self.points = np.column_stack([nodes["x"], nodes["y"], nodes["z"]]).astype(float)
        set_names = {}
        if isinstance(sets := mesh.get("elementsets"), h5py.Group):
            set_names = {int(np.ravel(ds.attrs["id"])[0]): str(name) for name, ds in sets.items() if "id" in ds.attrs}
        self.domains: dict[str, Domain] = {}
        for key, ds in self._group("meshes/0/domains").items():
            etype = int(np.ravel(ds.attrs["etype"])[0])
            if etype not in _ETYPE:
                raise ValueError(f"domain {key!r}: FEBio element type {etype} is not supported for viewing")
            name, vtk_type, n = _ETYPE[etype]
            conn = np.asarray(ds[:, 1 : 1 + n], dtype=np.int64)
            if (perm := _FROM_FEBIO.get(name)) is not None:
                conn = conn[:, perm]
            label = str(key)
            if re.fullmatch(r"domain\d+", label) and "id" in ds.attrs:
                label = set_names.get(int(np.ravel(ds.attrs["id"])[0]), label)
            self.domains[label] = Domain(label, name, vtk_type, conn, str(key), name in ("tri3", "tri6", "quad4", "quad8", "quad9"))
        self.surfaces: dict[str, Surface] = {}
        if isinstance(surfaces := mesh.get("surfaces"), h5py.Group):
            groups: dict[str, dict[str, str]] = {}
            for key in surfaces:
                base, _, other = str(key).partition("@")
                groups.setdefault(base, {})[str(key)] = other
            for base, copies in sorted(groups.items()):
                first = np.asarray(surfaces[next(iter(copies))])
                corners = 4 if int(first[:, 1].max()) in (4, 8, 9) else 3
                for name in copies:
                    if not np.array_equal(np.asarray(surfaces[name])[:, 1:], first[:, 1:]):
                        raise ValueError(f"surface copies of {base!r} do not have the same facets: {sorted(copies)}")
                self.surfaces[base] = Surface(base, first[:, 2 : 2 + corners].astype(np.int64), copies)
        self._owner_cache: dict[str, tuple[Domain, np.ndarray] | None] = {}
        states = self._group("states")
        self._state_keys = sorted((str(k) for k in states), key=int)
        self.times = [float(np.ravel(states[k].attrs.get("time", [np.nan]))[0]) for k in self._state_keys]

    @property
    def n_states(self) -> int:
        return len(self._state_keys)

    def _state(self, index: int) -> h5py.Group:
        return self._group(f"states/{self._state_keys[index]}")

    def variables(self, index: int = -1) -> list[Variable]:
        """The plot variables in a state (default: the last), by location."""
        out = []
        state = self._state(index)
        for location in ("node", "element", "surface"):
            group = state.get(f"{location}_data")
            if not isinstance(group, h5py.Group):
                continue
            for name, sets in group.items():
                first = next(iter(sets.values()), None) if isinstance(sets, h5py.Group) else None
                if isinstance(first, h5py.Dataset):
                    out.append(Variable(str(name), location, int(np.prod(first.shape[1:])) if first.ndim > 1 else 1))
        if "element_data/stress" in state and "surface_data/contact pressure" in state:
            out.append(Variable(TRACTION_PRESSURE, "surface", 1))
        return out

    def node_data(self, index: int, variable: str) -> np.ndarray | None:
        """(n_nodes, k) node data, or None if not plotted. pyfebio stores it under one
        node set's name, but it covers every node."""
        group = self._state(index).get(f"node_data/{variable}")
        if not isinstance(group, h5py.Group):
            return None
        for ds in group.values():
            if isinstance(ds, h5py.Dataset) and ds.shape[0] == len(self.points):
                return np.asarray(ds, dtype=float)
        return None

    def displaced_points(self, index: int) -> np.ndarray:
        u = self.node_data(index, "displacement")
        return self.points if u is None else self.points + u

    @property
    def h5(self) -> h5py.File:
        return self._h5

    def raw(self, index: int, location: str, variable: str, key: str, baseline: int | None = None) -> np.ndarray | None:
        """A dataset at a state, minus the same dataset at `baseline` (if given and
        present there). Derived surface variables (`fields.DERIVED_SURFACE`) are
        computed, (n, 1), for a surface (not its per-interface copies)."""
        if location == "surface" and is_derived(variable):
            data = self.traction_pressure(index, key)
            if data is not None and baseline is not None and (base := self.traction_pressure(baseline, key)) is not None:
                data = data - base
            return None if data is None else data[:, None]
        ds = self._state(index).get(f"{location}_data/{variable}/{key}")
        if not isinstance(ds, h5py.Dataset):
            return None
        data = np.asarray(ds, dtype=float)
        if baseline is not None:
            base = self._state(baseline).get(f"{location}_data/{variable}/{key}")
            if isinstance(base, h5py.Dataset) and base.shape == ds.shape:
                data = data - np.asarray(base, dtype=float)
        return data

    def element_data(self, index: int, variable: str, how: str, baseline: int | None = None) -> dict[str, np.ndarray]:
        """Domain -> (n_elements,) measure of `variable`, for the domains it is plotted on.
        With `baseline`, the measure of the change since that state (the field is
        subtracted before the measure, as the convergence QoIs' `baseline_time`). Nodal
        variables: `domain_node_data`."""
        if is_nodal(variable):
            raise ValueError(f"{variable!r} has values at the nodes, not per element: use domain_node_data")
        out = {}
        for name, d in self.domains.items():
            raw = self.raw(index, "element", variable, d.dataset, baseline)
            if raw is not None:
                out[name] = measure(raw, variable, how)
        return out

    def domain_node_data(self, index: int, variable: str, baseline: int | None = None) -> dict[str, np.ndarray]:
        """Domain -> (all nodes, k) nodal data (`Domain.to_nodes`), for the domains a nodal
        variable is plotted on."""
        raw = {name: (d, self.raw(index, "element", variable, d.dataset, baseline)) for name, d in self.domains.items()}
        return {name: d.to_nodes(variable, v, len(self.points)) for name, (d, v) in raw.items() if v is not None}

    def surface_data(self, index: int, variable: str, how: str, baseline: int | None = None) -> dict[str, dict[str, np.ndarray]]:
        """Surface -> {"": facet-wise sum over its copies, other surface: that copy}
        (a surface without copies has only ""), for the surfaces it is plotted on.
        `baseline` as in `element_data`. Derived variables: {"": the surface's value},
        for the surfaces it can be computed on."""
        if is_derived(variable):
            computed = {name: self.raw(index, "surface", variable, name, baseline) for name in self.surfaces}
            return {name: {"": measure(v, variable, how)} for name, v in computed.items() if v is not None}
        out = {}
        for name, s in self.surfaces.items():
            raw = {other: r for key, other in s.copies.items() if (r := self.raw(index, "surface", variable, key, baseline)) is not None}
            if not raw:
                continue
            values = {"": measure(np.sum(list(raw.values()), axis=0), variable, how)}
            if any(other for other in raw):  # copies: also each one on its own
                values |= {other: measure(v, variable, how) for other, v in raw.items()}
            out[name] = values
        return out

    def facet_owner(self, surface: str) -> tuple[Domain, np.ndarray] | None:
        """The solid domain a surface's facets are faces of, and each facet's element; None
        if there is none (e.g. a rigid body's shell)."""
        if surface not in self._owner_cache:
            facets, found = self.surfaces[surface].facets, None
            for d in self.domains.values():
                faces = _FACES.get(d.element_type[:3])
                if d.rigid_or_shell or faces is None or not np.isin(facets, d.connectivity).all():
                    continue
                if ((elements := _owners(d.connectivity, faces, facets)) >= 0).all():
                    found = (d, elements)
                    break
            self._owner_cache[surface] = found
        return self._owner_cache[surface]

    def traction_pressure(self, index: int, surface: str, tangential: bool = False) -> np.ndarray | None:
        """(n_facets,) contact pressure recovered from the solid's stress, -n . sigma . n
        (see the module docstring), on the facets in contact and 0 elsewhere; with
        `tangential` the tangential traction |sigma n - (n . sigma n) n| instead (0 for
        frictionless contact; its size against the pressure measures the recovery's
        error). None if no solid is under the surface or "stress" or "contact pressure"
        is not plotted."""
        s = self.surfaces.get(surface)
        if s is None or (owner := self.facet_owner(surface)) is None:
            return None
        domain, elements = owner
        stress = self.raw(index, "element", "stress", domain.dataset)
        contact = [c for key in s.copies if (c := self.raw(index, "surface", "contact pressure", key)) is not None]
        if stress is None or not contact:
            return None
        x = self.displaced_points(index)
        c = x[s.facets]
        if s.facets.shape[1] == 4:
            n = np.cross(c[:, 2] - c[:, 0], c[:, 3] - c[:, 1])
        else:
            n = np.cross(c[:, 1] - c[:, 0], c[:, 2] - c[:, 0])
        n /= np.linalg.norm(n, axis=1)[:, None]
        corners = 8 if domain.element_type.startswith("hex") else 4
        outward = c.mean(axis=1) - x[domain.connectivity[elements, :corners]].mean(axis=1)
        n *= np.sign(np.einsum("ij,ij->i", n, outward))[:, None]
        traction = np.einsum("fij,fj->fi", tensor_matrices(stress.reshape(len(stress), 6)[elements]), n)
        normal = np.einsum("fi,fi->f", traction, n)
        value = np.linalg.norm(traction - normal[:, None] * n, axis=1) if tangential else -normal
        in_contact = np.any([np.any(cp.reshape(len(c), -1) != 0, axis=1) for cp in contact], axis=0)
        return np.where(in_contact, value, 0.0)

    def state_at(self, time: float) -> int:
        """The state closest to `time`."""
        return int(np.argmin(np.abs(np.asarray(self.times) - time)))


class FebioScene:
    """VTK blocks of a `FebioResult`: `domains` (vtkUnstructuredGrid) and `surfaces`
    (vtkPolyData), sharing one vtkPoints. `set_state` moves the points; `color_by`
    attaches one measure of one variable (array name `field`), as cell data or averaged
    to the nodes."""

    ARRAY = "field"

    def __init__(self, result: FebioResult) -> None:
        import vtk
        from vtkmodules.util import numpy_support as ns

        self._vtk, self._ns = vtk, ns
        self.result = result
        self.points = vtk.vtkPoints()
        self.points.SetData(ns.numpy_to_vtk(result.points.copy(), deep=True))
        self.domains: dict[str, vtk.vtkUnstructuredGrid] = {}
        for name, d in result.domains.items():
            grid = vtk.vtkUnstructuredGrid()
            grid.SetPoints(self.points)
            grid.SetCells(d.vtk_type, self._cells(d.connectivity))
            self.domains[name] = grid
        self.surfaces: dict[str, vtk.vtkPolyData] = {}
        for name, s in result.surfaces.items():
            poly = vtk.vtkPolyData()
            poly.SetPoints(self.points)
            poly.SetPolys(self._cells(s.facets))
            self.surfaces[name] = poly
        #: block -> its nodes (every block holds all points; these are the ones it uses)
        self.block_nodes = {key: np.unique(self.connectivity(key)) for key in self.blocks()}

    def _cells(self, conn: np.ndarray):
        n, k = conn.shape
        offsets = self._ns.numpy_to_vtkIdTypeArray(np.arange(0, (n + 1) * k, k, dtype=np.int64), deep=True)
        ids = self._ns.numpy_to_vtkIdTypeArray(np.ascontiguousarray(conn.ravel(), dtype=np.int64), deep=True)
        cells = self._vtk.vtkCellArray()
        cells.SetData(offsets, ids)
        return cells

    def set_state(self, index: int, deformed: bool = True) -> None:
        xyz = self.result.displaced_points(index) if deformed else self.result.points
        self.points.SetData(self._ns.numpy_to_vtk(np.ascontiguousarray(xyz, dtype=float), deep=True))
        self.points.Modified()

    def color_by(
        self, index: int, variable: Variable | None, how: str, copy: str = "", smooth: bool = False, baseline: int | None = None
    ) -> dict[str, np.ndarray]:
        """Attach the field (array `field`) to every block that has it; the others lose
        theirs. Element and surface variables are cell data, or with `smooth` point data
        averaged from each block's own cells (no smearing across domains: a node on the
        cartilage-bone boundary gets the cartilage average in the cartilage block). Node
        variables are point data, and so are nodal element variables, per domain. `copy` selects one interface's copy of a surface
        variable ("" = the sum). `baseline`: show the change since that state.
        Returns "domain:<name>" / "surface:<name>" -> the values
        as shown (cell values, or point values at the block's nodes), e.g. for the colour
        range."""
        cell: dict[str, np.ndarray] = {}
        point: np.ndarray | None = None
        nodal: dict[str, np.ndarray] = {}  # per domain, over all nodes
        if variable is not None and variable.location == "element" and is_nodal(variable.name):
            data_by_domain = self.result.domain_node_data(index, variable.name, baseline)
            nodal = {f"domain:{n}": measure(v, variable.name, how) for n, v in data_by_domain.items()}
        elif variable is not None and variable.location == "element":
            cell = {f"domain:{n}": v for n, v in self.result.element_data(index, variable.name, how, baseline).items()}
        elif variable is not None and variable.location == "surface":
            data = self.result.surface_data(index, variable.name, how, baseline)
            cell = {f"surface:{n}": v[copy] for n, v in data.items() if copy in v}
        elif variable is not None and variable.location == "node":
            data = self.result.node_data(index, variable.name)
            if data is not None and baseline is not None and (base := self.result.node_data(baseline, variable.name)) is not None:
                data = data - base
            point = None if data is None else measure(data, variable.name, how)
        shared = None if point is None else self._array(point)
        shown: dict[str, np.ndarray] = {}
        for key, block in self.blocks().items():
            block.GetCellData().RemoveArray(self.ARRAY)
            block.GetPointData().RemoveArray(self.ARRAY)
            nodes = self.block_nodes[key]
            if shared is not None and point is not None:
                block.GetPointData().AddArray(shared)
                shown[key] = point[nodes]
            elif key in nodal:
                block.GetPointData().AddArray(self._array(nodal[key]))
                shown[key] = nodal[key][nodes]
            elif key in cell and smooth:
                averaged = _nodal_average(self.connectivity(key), cell[key], len(self.result.points))
                block.GetPointData().AddArray(self._array(averaged))
                shown[key] = averaged[nodes]
            elif key in cell:
                block.GetCellData().AddArray(self._array(cell[key]))
                shown[key] = cell[key]
            block.Modified()
        return shown

    def blocks(self) -> dict[str, vtk.vtkDataSet]:
        """ "domain:<name>" / "surface:<name>" -> block."""
        return {**{f"domain:{n}": g for n, g in self.domains.items()}, **{f"surface:{n}": p for n, p in self.surfaces.items()}}

    def connectivity(self, key: str) -> np.ndarray:
        kind, name = key.split(":", 1)
        return self.result.domains[name].connectivity if kind == "domain" else self.result.surfaces[name].facets

    def _array(self, values: np.ndarray):
        arr = self._ns.numpy_to_vtk(np.ascontiguousarray(values, dtype=float), deep=True)
        arr.SetName(self.ARRAY)
        return arr


def _nodal_average(conn: np.ndarray, values: np.ndarray, n_points: int) -> np.ndarray:
    """Cell values -> (n_points,) unweighted mean over the cells using each node (0 at
    nodes no cell uses)."""
    k = conn.shape[1]
    total = np.bincount(conn.ravel(), weights=np.repeat(np.asarray(values, dtype=float), k), minlength=n_points)
    count = np.bincount(conn.ravel(), minlength=n_points)
    return np.divide(total, count, out=np.zeros(n_points), where=count > 0)
