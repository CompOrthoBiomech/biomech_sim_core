# ADR-0017: Mesh convergence judged by pointwise RMS field change, not percentiles

- **Status:** Proposed; criterion partly superseded by ADR-0021 (gamma pass rate, free solves)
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
6. **Difference maps on the finest mesh** (added 2026-12-02; `difference_maps: true`).
   The step also writes `mesh_convergence_differences`, one multi-block VTKHDF file with
   a block per domain / surface (undeformed, with the finest level's displacement).
   Cell arrays per QoI:
   - `value_*`: each level's field as compared;
   - `diff_*`: finer minus coarser, signed, in the QoI's unit;
   - `rel_diff_*`: `diff_*` over the finer level's RMS. Its weighted RMS is exactly the
     QoI's relative change, so it shows which cells drive a failure.

   Items left out of the comparison are NaN. ParaView opens the file; in the dashboard,
   the map button of an rms QoI opens it at that QoI (diverging colours, low values can
   be hidden to see inside). It is an artifact of the verification activity rather than
   a separate export, so the evidence behind a verdict has provenance. VTKHDF rather
   than VTU because one file then holds volumes and surfaces. ~42 MB for knee_contact.

7. **Nodal stress and strain for the rms metrics** (added 2026-12-02). FEBio writes
   `stress` and `Lagrange strain` as one value per element. The assessed metrics now use
   `nodal stress` and `nodal strain` (Green-Lagrange), which FEBio extrapolates from the
   integration points to each element's nodes with the shape functions. They are averaged
   at the nodes within a domain (`Domain.to_nodes`) and interpolated directly.
   - Studies must plot both variables; result files grow about 3.6x (h0_5: 0.4 -> 1.4 GB).
   - The SPR variables also work but are not the default: they fit a patch of elements
     around each node, which is doubtful where tissue is thin, and on a tet4 test cube
     gave -3.1 to 1.3 MPa for a field of about -0.3 to -0.2 (FEBio 4.13). They are refused
     for tet4 domains. The nodal variables reduce to the element value there.
   - At h1_4's free surfaces, the 3rd principal stress from centroid averages differs from
     the nodal one by 30% (medial) and 22% (lateral meniscus), and 5-7% in cartilage.
   - **It did not change knee_contact's verdict** (same four solutions, h0_7 -> h0_5, worst
     QoI per region):

     | region | centroid | SPR | nodal |
     |---|---|---|---|
     | medial meniscus | 6.2% | 6.6% | 7.9% |
     | lateral meniscus | 4.5% | 4.9% | 5.3% |
     | femoral cartilage | 3.0% | 2.9% | 4.1% |
     | tibial cartilages | 2.0% | 1.9% | 2.5% |

     So the meniscal change is mostly not an artefact of the centroid output.

8. **Replay the finest level's rigid motion when a body is free to settle** (`replay`,
   added 2026-12-02; default in the template and knee_contact). Where a body with free
   translations comes to rest depends on the mesh, so the levels would be compared in
   slightly different poses. Instead:
   - the finest level settles freely and `rigid_motion` records its path;
   - every coarser level is solved again (`<level>/replay`) with the path prescribed on the
     free axes (`params["prescribed_motion"]` for the study's `build_model`); loads on
     other axes are unchanged. The fields are compared between these solves;
   - the free solves are compared on their own: `settled_translation`, with its change in
     mm. `replay_force` is the force that holds a level on the path. Both are reported,
     not assessed. A level that does not follow the path is an error.

   Use it whenever a rigid body has free translations; `replay: {}` when all are held.
   Free rotations are not supported (error). It costs one more solve per coarser level,
   not of the finest one. Holding the translations at 0 would also align the levels, but
   in a pose the joint does not settle in.
9. **Gamma index, reported next to the RMS change** (`gamma`, added 2026-12-02): the volume
   fraction where the levels agree within 5% of the finest level's p99 or a 0.05 mm
   shift, as in radiotherapy dose comparison. It uses the closed form with the local
   gradient (Bakai et al. 2003), valid for shifts well below the element size. The same
   fraction without any shift is reported too. Not assessed: slack can hide mesh error, so
   the distance comes from the measured change of the settled position, not the element size.

## Consequences
- **knee_contact (2026-12-01; same four solved levels, only the comparison re-run):**
  - The RMS changes fall steadily with refinement (worst per level: 15.0%, 13.6%,
    6.5%), about halving per level from h1_0 on.
  - At the production level h0_7, all cartilage and contact-pressure QoIs change
    <= 4.2%. The menisci's 3rd principal (compressive) stress does not pass: 6.5%
    medial, 6.1% lateral, and medial compressive strain is 5.9%. So the verdict for h0_7
    becomes **not_converged** at 5%, where the percentile criterion gave converged
    (worst 3.2%).
  - These numbers are from before the menisci became softer (E 20 / fibres 120 MPa) and
    were remeshed (0.5 mm, kneemesh 0.2.5). With those, h0_7 changes 6.2% (medial meniscus,
    3rd principal stress), still **not_converged**; the lateral meniscus, cartilage and
    contact pressure pass.
  - The difference maps (2026-12-02) put that change at the contact patches: 79% of the
    medial meniscus's squared difference is within 1 mm of a contact-patch edge, in 29%
    of the compared volume (centroid variables).
  - With the nodal variables (item 7) h0_7 is still **not_converged**: 7.9% (medial
    meniscus, 3rd principal strain). 
  - **The femur's motion is not the cause either** (items 8 and 9). Its settled translation
    is 2.14, 2.04, 1.98, 1.94 mm from h1_4 to h0_5 (0.044 mm from h0_7 to h0_5). Replaying
    h0_5's path takes <= 3.2 N sideways against the 1000 N load, and changes h0_7 -> h0_5 to:

    | region | worst RMS change, free | replayed | lowest gamma pass, free | replayed |
    |---|---|---|---|---|
    | medial meniscus | 7.9% | 7.8% | 95.8% | 96.3% |
    | lateral meniscus | 5.3% | 5.4% | 98.0% | 97.6% |
    | femoral cartilage | 4.1% | 4.5% | 98.5% | 98.2% |
    | medial tibial cartilage | 2.5% | 3.5% | 99.4% | 98.9% |

    A 0.05 mm shift adds at most 1 point to the gamma pass rates, so what differs is
    magnitude, not position.
  - The difference is local: 3-4% of the medial meniscus's compared volume has gamma > 1 and
    holds 50-69% of the squared difference (3rd principal stress, strain). The levels'
    undeformed contact surfaces are 0.003-0.008 mm apart (RMS, where in contact). h0_7 is
    **not_converged** at 5%. Next step is the owner's call.
- **Meniscal stress gets its own tolerance, 7.5%** (owner, 2026-12-03; `tolerance` on a
  metric overrides the study's 5%). With kneemesh 0.2.6 (smoother contact surfaces), E 10
  (cartilage) / 5 MPa (meniscal ground substance) and `solver.max_refs: 50`, the free solves
  at full load change from h0_7 to h0_5 by:

  | region | stress | strain | tolerance (stress / strain) |
  |---|---|---|---|
  | lateral meniscus | 5.9% | 4.7% | 7.5% / 5% |
  | medial meniscus | 5.7% | 3.8% | 7.5% / 5% |
  | cartilage | 2.8% | 3.6% | 5% / 5% |
  | contact pressure | 2.1% | | 5% |

  The meniscal stress changes are 7-12% from h1_0 to h0_7, so they about halve per level,
  where on 0.2.5 the medial meniscus had stalled. At least 97.6% of each region's compared
  volume has gamma <= 1. A finer production meniscus would meet 5% at a cost to every
  solve. Differences in meniscal stress below about 7.5% should not be read as more than
  mesh error. These are free solves, two of them made outside the pipeline; the replayed
  verdict is still to come.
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
  - Richardson extrapolation / GCI on the RMS changes (ADR-0012).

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
