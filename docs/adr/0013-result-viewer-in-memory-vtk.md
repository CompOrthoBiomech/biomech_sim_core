# ADR-0013: Result viewer - trame over in-memory VTK built from the HDF5

- **Status:** Proposed
- **Date:** 2026-11-24

## Context
- Results need a 3-D view in the browser: fields over time, deformed shape, and
  contact pressure on the cartilage surfaces.
- ADR-0010 planned a third tier per run: a `.vtkhdf` built from the pyfebio HDF5.
  Writing it needs the same mapping from HDF5 to VTK datasets that a viewer needs.
  It would also store a second full copy of every result's fields.
- FEBio writes each surface to the plot file once, with only the first interface's
  contact pressure. So knee_contact gives every interface its own copy of its surfaces
  (`<surface>@<other surface>`; ADR-0012). FEBio Studio then shows a surface as
  overlapping copies, mostly zeros, and no longer shows the total pressure on it.
- `docs/open-questions.md` #9 leans towards trame for the UI, and against Girder: it
  would duplicate the catalog.

## Decision
- **No stored VTKHDF tier.** `biomech_sim_core.io.febio_result` reads the pyfebio HDF5
  lazily:
  - `FebioResult` parses the mesh once (h5py, numpy) and reads one dataset at a time,
    for the state and variable asked for.
  - `FebioScene` builds VTK blocks in memory: one `vtkUnstructuredGrid` per domain and
    one `vtkPolyData` per surface. All blocks share one `vtkPoints`, so changing the
    state only replaces the points (the deformed shape) and the shown arrays.
  - Each surface's per-interface copies are merged into one block. The field is the
    facet-wise sum (each facet is in contact through one interface at a time), and
    each copy is still available on its own.
  - Derived measures (effective, principal values, components, magnitude) are
    computed on read, with the same code as the convergence QoIs
    (`biomech_sim_core.fields`).
- **Viewer:** `biomech_sim_core.dashboard`, behind a `dashboard` extra (trame, trame-vtk,
  trame-vuetify), started with `biomech-sim-viewer <study root>`:
  - it lists the HDF5 results referenced by the study's handles, and reads their blobs
    in place (`LocalBlobStore.local_path`, read-only);
  - VTK renders on the server (remote view), because the meshes have about 230k
    elements and sending the geometry to the browser for local rendering is
    impractical;
  - `dashboard.pipeline.ResultView` (actors, colour, range, camera) is separate from the
    UI, so it can be tested and also used for screenshots without a browser.
- **A VTKHDF export, if needed later** (e.g. to open a result in ParaView), is an
  on-request conversion of a `FebioScene`. It would be a derived artifact that GC can
  evict and that can be rebuilt.

## Consequences
+ No extra stored copy per run. Opening a 229k-element result takes about 0.02 s, and
  the scene about 0.2 s.
+ The viewer shows the total contact pressure on each surface, which FEBio Studio
  currently doesn't.
- ParaView can't open a result directly until the VTKHDF export exists.
- Only element types with a known FEBio-to-VTK mapping are supported: hex8/20/27,
  tet4/10, tri3/6, quad4/8/9. Quadratic surfaces are drawn with their corner nodes
  only.
- One user at a time per server process; several users need trame's launcher.
- Follow-ups:
  - panels for the mesh-convergence table and summary, with the region of a failing
    QoI highlighted;
  - selecting results from the catalog instead of handles: done by the dashboard
    (ADR-0014), which also makes the viewer a panel and lets the reader take a file
    object (reads over SMB or HTTP ranges).

## Alternatives considered
- **VTKHDF for every run (ADR-0010 tier 3):** stores a second copy of the fields, and
  still needs this conversion code. Rejected as the default; kept as an on-request
  export.
- **Girder:** a file, folder and metadata store with its own database, so it would
  duplicate the catalog. Not used for the viewer.
- **Local rendering in the browser (vtk.js):** ships the full geometry to the browser;
  too heavy at these mesh sizes. trame-vtk could switch to it for small meshes.
