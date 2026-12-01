# ADR-0017: Mesh convergence judged by pointwise RMS field change, not percentiles

- **Status:** Proposed
- **Date:** 2026-12-01

## Context
ADR-0012 judged mesh convergence by tail statistics of each level on its own: the
99th / 95th percentile of a measure (principal or effective stress and strain, contact
pressure) over a domain's elements, compared from level to level. A tail statistic
can stay the same while the field changes: a hot spot can move, spread or change shape
between levels and keep the same percentile. Percentiles also count elements, not
volume.

The owner's usual practice is to interpolate each coarser mesh's field onto the finest
mesh with `vtkProbeFilter` and compare the fields point by point (e.g. an RMS
difference). That compares the same material points, so a change in where a field is
high counts as a change.

## Decision
1. **New statistic `rms` for `FieldMetric`** (`steps.verification.field_differences`).
   For every level, the field (each item's tensor or scalar, after the baseline is
   subtracted and copies of a surface are summed) is interpolated to the element (facet)
   centres of the finest level, in the undeformed configuration
   (`biomech_sim_core.io.transfer.probe`). Then the measure (principal, effective,
   value) is taken. The change from level a to level b is
   `RMS_w(m_a - m_b) / RMS_w(m_b)`, weighted by the finest items' volume (area). This
   is the relative L2 norm of the difference over the region. It goes in
   `rel_change_to_finer` / `rel_diff_to_finest`, and the existing verdict logic and
   dashboard use it unchanged.
2. **Interpolation `point` by default.** The element values are averaged to the nodes
   within the domain (`vtkCellDataToPointData`) and interpolated with the shape
   functions. The finest level goes through the same smoothing, so every level is
   treated alike. Without that, the comparison against the finest level mixes smoothed
   and raw fields: h0_7 -> h0_5 then showed 3-13% instead of 1.5-6.5%. `cell`
   (piecewise constant) is available as an option. It adds about one coarse element's
   gradient of mapping error: 5-18% at h0_7 -> h0_5.
3. **Near-zero exclusion as before, applied to either level.** An item is compared when
   its measure is at or above the threshold (`thresholds` / `threshold`) in **either**
   level. With `nonzero_only`, it is compared when it is in contact in either level.
   So unloaded tissue doesn't dilute the RMS, but load that moves to new items still
   counts.
   **Optional relative cut-off (`relative_threshold`, `relative_to`):** additionally
   leave out items below a fraction of the finest level's 99th percentile of |value|
   over the region. The percentile is used rather than the max because concentrations
   don't converge and would move the cut-off; `relative_to: 100` uses the max. There is
   one cut-off per region and time, applied to every level, and the table's `cutoff`
   column records it. The library default is off. knee_contact and the template use
   0.1 x p99. Measured in knee_contact at h0_7 (2026-12-01):
   - none / 0.05 / 0.1 / 0.2 x p99, and 0.1 x max, change every RMS QoI by <= 0.6
     points. Contact pressure changes most: 4.2 -> 3.7% at 0.1.
   - The RMS normalized by the region's own RMS is already dominated by the high values,
     unlike a per-item |change| / |value|, which low values blow up. Not used for that
     reason.
   - Meniscal compression stays at 5.9-6.5% at every cut-off: its change is in the
     loaded tissue.
4. **Points outside a coarser mesh.** Fine cell centres beyond a coarser mesh's faceted
   boundary, or facet centres just off a coarser surface, are not found by
   `vtkProbeFilter`. These take the value at the closest point of the coarser mesh
   (`vtkStaticCellLocator`, using the cell's shape functions there) when it is within
   `snap` x the coarser element size (default 0.5). Points further away are left out
   and reported as `n_unmapped`. In knee_contact, `vtkProbeFilter` found 98-99% of the
   volume centres directly and none were unmapped. The contact surfaces needed snaps
   of <= 0.07 mm.
5. **Defaults: rms assessed, tails reported.** `DEFAULT_METRICS` assesses the RMS change
   of the 1st and 3rd principal Cauchy stress and Green-Lagrange strain. The peaks and
   99th / 95th percentiles stay in the table with `assess: false`. The `tolerance`
   (5%) is unchanged.

## Consequences
- **knee_contact (2026-12-01; same four solved levels, only the comparison re-run):**
  - The RMS changes fall steadily with refinement (worst per level: 15.0%, 13.6%,
    6.5%), about halving per level from h1_0 on.
  - At the production level h0_7, all cartilage and contact-pressure QoIs change
    <= 4.2%. The menisci's 3rd principal (compressive) stress does not pass: 6.5%
    medial, 6.1% lateral, and medial compressive strain is 5.9%. So the verdict for h0_7
    becomes **not_converged** at 5%, where the percentile criterion gave converged
    (worst 3.2%).
  - Next step is the owner's call: refine the menisci, accept a looser tolerance for
    meniscal compression, or look at where the difference is.
- Re-running only the `mesh_convergence` rule reuses every solved level; Snakemake
  re-runs it when its config changes. The comparison takes ~10 s for knee_contact's four
  levels (up to 229k elements).
- New table columns for rms rows: `interpolation`, `n_unmapped`, `max_snap_distance`,
  `rms_diff_to_finer`, `rms_diff_to_finest`. For rms rows, `value` is each level's RMS
  over its loaded items on the finest mesh, and `n_items` counts the finest mesh's
  items.
- An rms metric needs every level's mesh in its result (`meshes/0`, which pyfebio
  writes). Studies with only tail metrics are unaffected.
- `FebioResult.raw` (formerly `_raw`) and `FebioResult.h5` are now public.
- New studies get the sub-workflow from the template (ADR-0012 decision 5), with these
  defaults.
- Not done yet:
  - comparing on the finest mesh's nodes instead of element centres;
  - Richardson extrapolation / GCI on the RMS changes (ADR-0012);
  - a 3-D view of the difference field in the dashboard. That would show where meniscal
    compression changes.

## Alternatives considered
- **Keep percentiles as the criterion:** they miss hot spots that move. They are kept
  in the table as supporting information.
- **Compare on each pair's finer mesh instead of always the finest:** each pair would
  then be measured on a different set of points, so the changes would not be
  comparable from level to level. Using the finest mesh also matches the owner's
  practice.
- **Piecewise-constant mapping (`cell`) as the default:** its own mapping error is
  first order in the coarse element size and dominated the changes.
- **Max (L-infinity) difference:** sits at the same contact edges and attachments as
  the peaks, which do not converge (ADR-0012).
