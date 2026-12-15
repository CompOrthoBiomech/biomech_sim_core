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
- Where would the dashboard run? The blob store is on a campus file share (SMB) or cluster
  group storage, the catalog is Postgres (the host is still open, ADR-0008), and cloud
  hosting is not assumed. A trame app always has a Python process (state, data reading, VTK) and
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
     - Blobs are read from the share's mount, in place.
     - The catalog is reached over the campus VPN, or loaded from study spools until the Postgres
       catalog exists.
     - Nothing is copied to the laptop except the bytes being viewed.
   - **Hosted (later):** the app runs on the machine with the catalog and blobs (the
     central-IT VM, ADR-0008). Collaborators need only a browser.
     - trame's launcher gives each user their own process.
     - For results still on cluster scratch, run it on a node over an SSH tunnel.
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
     environment, code ref, status) and its lineage (upstream and downstream), with a
     download link. The main area shows a preview chosen by artifact `kind` and format
     (`dashboard.preview`):
     - an HDF5 `simulation_result`: the 3-D result panel;
     - meshes (VTU, VTP, legacy VTK, STL, multi-block VTKHDF): one actor per block,
       starting with the volume blocks only (kneemesh's VTKHDF also holds its surface
       sets), optionally coloured by an array;
     - segmentations (NRRD, NIfTI, MHA): one smoothed surface per label, in the
       image's physical frame (origin, spacing, direction), so it overlays the meshes;
     - text (logs, `.feb`, JSON, YAML, XDMF): up to 400 kB; larger files show their
       first fifth and last four fifths of that (a log's end is what matters). About
       1 MB took several seconds to reach and render in the browser;
     - Parquet tables: the first 500 rows;
     - a `mesh_convergence` activity's outputs: the convergence panel (below);
     - anything else: metadata only. Image (CT/MR) slices are not done yet.
   - **Downloads:** `GET /download/<artifact id>` on the dashboard's own server
     serves a catalogued artifact's blob as `<name>__<handle label><suffix>`. It never
     serves arbitrary paths: unknown ids are 404. Hosted mode needs authentication in
     front of it (as for the whole app). The link is a plain `<a download>`: a
     navigation to it would close the app's websocket.
   - **Pipeline graph** (a study, workflow, subject or stage selected): one node per
     stage (activity name), an edge where a stage used an artifact another stage
     made, coloured by phase (data and geometry / model and simulation / V&V and
     calibration / other), with run and failure counts. Stages outside the selected
     workflow that feed it (e.g. production's ingest used by mesh convergence) are
     dashed. **Cycles are expected.** The provenance graph is acyclic (each iteration
     makes new artifacts), but its stages need not be: an optimisation loop
     (simulate -> compare -> update -> build -> simulate) is a cycle, and a stage
     using its own output is a self-loop. The layout (`dashboard.graph`, no Graphviz)
     breaks cycles by depth-first search in the order stages first ran, draws the
     closing edges as dashed loops back, and layers the rest left to right. Clicking
     a stage opens it in the tree.
   - **Runs:** a study, workflow, subject or stage lists its runs (activities),
     newest first, with **failed only** as a filter. Each run shows its state
     (current: made an artifact the handles point to; superseded; failed), subject,
     host and duration, and expands to the error, the parameters and links to its
     outputs. Graph nodes read e.g. "1 current / 23 runs". GC evicts files, never the
     records of runs, so the totals include every troubleshooting run. A stage with
     only failed runs has no artifacts and so no tree node; clicking it in the graph
     still lists its runs.
   - **Convergence panel** (`dashboard.convergence`): the verdict, the levels and the
     QoI table (values per level, change at the production level, failing first).
     Clicking a QoI opens the production level's result showing exactly that QoI's
     field: variable, measure, region, time, and the change since its
     `baseline_time` (the viewer can now subtract a baseline state). The camera looks
     at the largest values (for surfaces, along their mean outward normal, e.g. up at
     the femoral contact patch). Horn exclusions are not applied in the view, and it
     says so.
   - **Layout:** drawer | details | main area, both widths set by dragging a handle
     and remembered by the browser (client-only state, so a drag sends nothing to
     the server). Panels too narrow for their content scroll sideways and show a
     shaded edge with a chevron on the side that is cut off. The pipeline graph opens
     fitted to its panel, top to bottom by default (pipelines are long chains and the
     panel is tall; left to right is a toggle), and zooms with the wheel, pans by
     dragging, with fit / zoom / 1:1 buttons. This lives in
     `dashboard/static/dashboard.js`: trame templates cannot reach `window`, and
     trame's widgets drop unknown (`data-*`) attributes, so the script hooks on CSS
     classes.
   - **Planned:** compare-runs (side-by-side metadata and QoIs, MLflow-style) and
     image slice previews.
7. **The 3-D viewer is a panel.**
   - `dashboard.result_panel.ResultPanel` builds its controls and view into a container
     it is given. Its trame state names are prefixed, so it does not clash with other
     panels.
   - `biomech-sim-viewer` stays as a one-study shell around it; `biomech-sim-dashboard`
     is the full app.

## Update 2026-12-15: filters on metadata values
Fuzzy search matches text only, so it cannot answer "every mesh whose worst element has
a scaled Jacobian below 0.3". `catalog.browse` gains filters:

- `Condition(field, op, value)`: a dotted path into an artifact's metadata
  (`quality.scaled_jacobian_min`, `solver.name`) or `labels.<key>`; operators `<`,
  `<=`, `>`, `>=`, `==`, `!=`, `contains`. Numbers compare as numbers, text exactly,
  alphabetically or by substring; an artifact without the field never matches.
- `Browser.find(kind, conditions)` returns the matching artifacts (current only unless
  asked), worst first for a `<`/`>` condition; `Browser.kinds()` and `Browser.fields(kind)`
  list what can be filtered, with each field's type.
- The dashboard's *Filter by kind and metadata* panel builds the conditions (an artifact
  must meet all of them), lists the matches with the values tested, and narrows the
  tree to them; text search then works within the matches.

They run on the in-memory catalog, so they need no database, from spools or a
`PostgresCatalog.snapshot()`. With a shared catalog, the same filter is a JSONB query
(`(metadata->'quality'->>'scaled_jacobian_min')::float < 0.3`) served by the GIN index
of ADR-0001; a Postgres-backed `find` can translate conditions to that when catalogs
grow too large to load.

## Consequences
+ No data service has to exist before the dashboard is useful: the local mode works
  today, against the spools and the mounted blob store.
+ A laptop reads megabytes per view, not whole results.
+ Notebooks and the dashboard share the search and lineage code.
- SMB and HTTP add latency per read. That is fine at one dataset per (state, variable).
  It would not be fine for a reader that touches many small datasets, so keep reads
  coarse.
- The local mode needs the VPN and the share's mount. The hosted mode needs the
  catalog VM (ADR-0008, still open).
- `pg_trgm` is a Postgres extension that a database superuser must enable once. It
  ships with standard Postgres builds.
- With no API layer, non-Python tools (e.g. a separate web front end) can't query the
  catalog yet (see decision 1).
- One trame process serves one user's view state; hosted use needs the launcher.
- The `dashboard` extra now includes SimpleITK and polars (segmentation and table
  previews).
- The mesh and segmentation readers (VTK, SimpleITK) need a file path, so those
  previews use the blob's local path. Over HTTP they would have to fetch the file
  first; only the FEBio result reader reads ranges.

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
