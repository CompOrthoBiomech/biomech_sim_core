# ADR-0014: Dashboard - one trame app, run locally or hosted, reading only what is shown

- **Status:** Accepted (owner, 2026-11-25)
- **Date:** 2026-11-25

## Context
- ADR-0013 added a 3-D result viewer. The owner wants it to be one panel of a larger
  dashboard. The dashboard would offer:
  - fuzzy search to find a set of studies;
  - a tree of the found studies, their stages and their artifacts;
  - each artifact's metadata and lineage;
  - previews such as the 3-D result viewer.
- Open question #9 proposed a read-only FastAPI service over the catalog, with a
  browser UI on top, possibly trame.
- Where would the dashboard run? The blob store is on CougShare (SMB) or Kamiak
  `/data`, the catalog is Postgres (the host is still open, ADR-0008), and there is no
  cloud budget. A trame app always has a Python process (state, data reading, VTK) and
  a browser page. The question is where the Python process runs relative to the data.
- Results are large, but each view needs little of them. Take knee_contact `h0_5`
  (305k nodes, 229k hex8 elements, 11 states) as an example:

  | Piece | Size |
  |---|---|
  | Whole HDF5 | 212 MB |
  | Every variable in one state | 16 MB |
  | Stress in one state | about 5 MB |

  pyfebio writes every dataset contiguously, without compression or chunking. So each
  (state, variable) is one byte range of the file, and a reader that can seek fetches
  only that range.
- `PostgresCatalog` is still a stub. Today the provenance is in each study's spool,
  which `ingest_spool` can load into the in-memory catalog: 582 records for
  knee_contact, loaded in 0.15 s.

## Decision
1. **One trame app is the whole dashboard** (`biomech_sim_core.dashboard`, `dashboard`
   extra). Search, tree, metadata, lineage and previews are panels of one Python
   process. There is no separate web API for now. Search, tree and lineage queries are
   plain library functions (`biomech_sim_core.catalog.browse`), so notebooks use the
   same code. A FastAPI layer (open question #9) is added only when a non-Python client
   needs it.
2. **The same code runs two ways:**
   - **Local (first):** the app runs on the user's machine.
     - Blobs are read from the CougShare mount, in place.
     - The catalog is reached over VPN, or loaded from study spools until the Postgres
       catalog exists.
     - Nothing is copied to the laptop except the bytes being viewed.
   - **Hosted (later):** the app runs on the machine with the catalog and blobs (the
     WSU ITS VM, ADR-0008). Collaborators need only a browser.
     - trame's launcher gives each user their own process.
     - For results still on Kamiak scratch, run it on a node over an SSH tunnel.
3. **Read only what is shown.**
   - `FebioResult` takes a path or any seekable binary file object, and reads one
     (state, variable) dataset at a time (ADR-0013).
   - Blob stores gain `open(digest)`, which returns a read-only file object. It is a
     local file today. An HTTP blob reader using byte-range requests can be added later
     with no change to the viewer; any web server in front of the blob store serves
     ranges (no HDF5 server such as HSDS is needed).
4. **Draw on the server by default; the browser can draw small meshes.**
   - `VtkRemoteView` sends images, so mesh data stays in the Python process.
   - On a hosted VM without a GPU, drawing is software-only. If that is too slow on the
     finest meshes, use `VtkRemoteLocalView` so the browser draws while the user
     interacts.
5. **Search uses Postgres trigram matching (`pg_trgm`)**, not a separate search
   service.
   - It runs over study slugs and titles, subject pseudonyms, workflow names, activity
     names and types, artifact names, kinds and formats, labels, and metadata text.
   - The in-memory catalog does the same trigram scoring in Python, so local and hosted
     modes rank results alike.
   - `schema.sql` creates the extension and the trigram indexes.
6. **What the dashboard shows** (layout borrowed from Girder, XNAT/OHIF, MLflow/W&B and
   Dagster; none of them adopted):
   - **Search box:** fuzzy matches, each opening its place in the tree.
   - **Tree:** study -> workflow (production `knee_contact`,
     `knee_contact_mesh_convergence`, ...) -> subject -> stage (activity name) ->
     artifacts, newest first.
     - Artifacts that a study's current handles point to are marked *current*, and
       only those are shown unless "show superseded" is on. Re-runs otherwise bury
       the current results; knee_contact has 62 model builds.
   - **Detail panel:** the artifact's metadata, its generating activity (parameters,
     environment, code ref, status) and its lineage (upstream and downstream).
     - A preview is chosen by artifact `kind` and format: an HDF5 `simulation_result`
       opens the 3-D result panel. Image, mesh and table previews come later.
     - Unsupported kinds show metadata only.
   - **Planned:** compare-runs (side-by-side metadata and QoIs, MLflow-style; the
     mesh-convergence panel is a case of it) and a lineage graph.
7. **The 3-D viewer is a panel.**
   - `dashboard.result_panel.ResultPanel` builds its controls and view into a container
     it is given. Its trame state names are prefixed, so it does not clash with other
     panels.
   - `biomech-sim-viewer` stays as a one-study shell around it; `biomech-sim-dashboard`
     is the full app.

## Consequences
+ No data service has to exist before the dashboard is useful: the local mode works
  today, against the spools and the mounted blob store.
+ A laptop reads megabytes per view, not whole results.
+ Notebooks and the dashboard share the search and lineage code.
- SMB and HTTP add latency per read. That is fine at one dataset per (state, variable).
  It would not be fine for a reader that touches many small datasets, so keep reads
  coarse.
- The local mode needs the VPN and the CougShare mount. The hosted mode needs the ITS
  VM (ADR-0008, still open).
- `pg_trgm` is a Postgres extension that a database superuser must enable once. It
  ships with standard Postgres builds.
- With no API layer, non-Python tools (e.g. a separate web front end) can't query the
  catalog yet (see decision 1).
- One trame process serves one user's view state; hosted use needs the launcher.

## Alternatives considered
- **Girder as the dashboard:** keeps its own MongoDB with its own folders and
  metadata, which would duplicate the catalog and drift from it. We borrow its layout
  instead.
- **A FastAPI service first, with a JavaScript front end:** two code bases and a
  deployment to run before anything is visible. Deferred until a non-Python client
  exists.
- **Copy whole results to the laptop (fetch, then view):** 100-200 MB per result,
  mostly unused. Kept for offline work (`biomech_sim_core.fetch`), but not for
  viewing.
- **HSDS / h5serv (HDF5 over REST):** another service to run. Byte-range reads of
  contiguous datasets give the same partial reads from any web server.
- **Elasticsearch / OpenSearch for search:** another service. Trigram search in
  Postgres is enough for catalog-sized text.
