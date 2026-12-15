# ADR-0010: FEBio results - xplt archive, HDF5 analysis copy, VTKHDF for viewing

- **Status:** Proposed
- **Date:** 2026-11-18

## Context
- FEBio writes `.xplt` (proprietary binary). pyfebio converts xplt -> HDF5.
- FEBio can export VTK per time step, which could be assembled into multiblock
  VTKHDF, but surface (facet) variables such as contact pressure are likely lost.
- Reviewing pyfebio `xplt.py` (2026-11-18):
  - surface data **is** kept: `states/<n>/surface_data/<var>/<surface>`;
  - object sections (rigid bodies, connectors: point/line objects) are parsed
    but **not written** to HDF5 (*written since pyfebio 0.3.2*);
  - state-level object data appears to have no entry in its variable lookup
    (`var_lut`), so files containing it may fail to convert. Needs a test with a
    rigid-body model (e.g. `three_cylinder_joint`);
  - edge data (`PLT_DIC_EDGE`) is not handled;
  - surface datasets copy their `faces` array into HDF5 attributes as well
    (attrs loop excludes `"surfaces"`, not `"faces"`), which may hit HDF5's 64 KB
    attribute limit on large contact surfaces.

## Decision
- **Three tiers per run**, each a separate artifact linked by `conversion` activities:
  1. `.xplt` - raw archive (source of truth).
  2. pyfebio `.hdf5` - analysis copy (h5py/polars).
  3. `.vtkhdf` - visualisation (ParaView, trame), built **from the HDF5**, with
     surface variables placed on per-surface blocks (matches kneemesh's
     `surfaces` block layout), not from FEBio's VTK export.
     *Amended by ADR-0013:* not stored per run. The viewer builds the VTK objects
     from the HDF5 in memory; a `.vtkhdf` is an on-request export.
- **xplt eviction gate:** an `.xplt` is evictable only when a `qc` activity has
  verified the HDF5 against it: same number of states and times; every dictionary
  variable present for every domain/surface/nodeset; no unsupported sections
  (objects, edges) in the source. The check's JSON report is an artifact.
  Until pyfebio covers objects, models with rigid bodies/connectors keep their xplt.
- QoIs (peak contact pressure, contact area, kinematics) are extracted from the
  HDF5 into Delta tables.

## Consequences
+ Storage can be reclaimed safely, with evidence, rather than on trust.
+ The fidelity check doubles as a pyfebio regression test across FEBio versions.
- Requires the fidelity-check tool (could live in pyfebio itself).
