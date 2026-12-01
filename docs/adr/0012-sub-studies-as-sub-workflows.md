# ADR-0012: Sub-studies (mesh convergence, calibration, validation) as sub-workflows of one study

- **Status:** Accepted. Decisions 1-5 are implemented (4 by ADR-0015).
  The default QoIs and criterion of decision 3 are revised by ADR-0017 (pointwise RMS field change).
- **Date:** 2026-11-23

## Context
A study needs supporting analyses besides its production runs: mesh convergence
(calculation verification), material/boundary-condition calibration, and validation
against experiments. These analyses share the study's subjects, segmentations and FE
model, and their results become V&V40 credibility evidence for the study's context of
use (ADR-0007).

Before this ADR there was nowhere to put them. A copier study (ADR-0011) has one
Snakefile and one `workflow_name`. The catalog has `Study` and then `WorkflowRun`, with
nothing in between. `Activity.activity_type` had `verification` and `validation`, but no
type for calibration.

Making each sub-study its own copier study looks tidy, but it would split the record. The
same segmentation would be ingested under several study ids. `downstream_artifacts()`
could then no longer show that correcting a segmentation invalidates the convergence and
validation evidence. A V&V40 matrix would also have to span studies.

## Decision
1. **A sub-study is a sub-workflow inside the study repo, recorded under the same
   `Study`.** Each sub-study gets these files:
   - `workflows/<name>.smk`, run from the study root with
     `uv run snakemake -s workflows/<name>.smk --profile profiles/<profile>`;
   - `config/<name>.yaml`, read on top of `config/config.yaml`. It holds only its own
     top-level section, so the Kamiak profile's `configfile` list (which re-applies
     `config.yaml`) can't override it.

   The sub-workflow records its runs as `workflow_name = "<study workflow_name>_<name>"`.
   It shares the study's data, blob store, spool and Delta root. It declares the same
   upstream rules (ingest, B-rep) with the **same handle paths** as the production
   Snakefile, so if production has already run, it reuses those exact artifacts instead
   of making copies. Its own outputs go under `handles/<name>/`.
   Rule names match production where the job is the same (`kneemesh_mesh`, `run_febio`),
   so the Kamiak profile's resources apply unchanged.
   Snakemake locks the working directory, so production and sub-workflows run one at a
   time, not in parallel.
2. **Activity types:** mesh convergence is `verification` and comparison with
   experiment is `validation` (unchanged). The new type `calibration` covers parameter
   identification. Calibration fits the model to data, so it is **not** validation
   evidence. Keeping the types separate means a credibility query can't count a
   calibration fit as validation. The data a calibration fits to should be different
   from the data used to validate.
3. **Mesh convergence is a shared step**,
   `biomech_sim_core.steps.verification.mesh_convergence`. The worked example is
   `workflows/knee_contact/workflows/mesh_convergence.smk`.
   - **Levels:** each refinement level is a set of overrides deep-merged
     (`workflow.deep_merge`) into the config's `kneemesh.mesh`, listed coarse to fine.
     The level `{}` is the production mesh. Each level is built, run and converted by
     the same steps and study model as production.
   - **Default QoIs:** for each deformable domain, at the chosen analysis times, the 1st
     principal value's upper tail and the 3rd principal value's lower tail of **Cauchy
     stress** (`stress`) and **Green-Lagrange strain** (`Lagrange strain`). Each is taken
     at the 99th and 95th percentile over the domain's elements; for the lower tail that
     means the 1st and 5th percentiles. These are computed from FEBio's `mat3fs`
     components, in the order xx, yy, zz, xy, yz, xz. Units come from the result's
     `UnitSystem` (stress) or are `1` (strain).
   - **Peaks are reported, not judged:** the single-element max/min is in the table with
     `assess: false`. In knee_contact, peaks at contact edges and rigid attachments kept
     growing with refinement (e.g. femoral cartilage peak 1st principal strain went
     0.061 -> 0.158 over the four levels), so including them would make every verdict
     `not_converged`. Any metric's `assess` can be changed in the config.
   - **Meniscal horns are excluded (`horn_exclusion`):** elements within a fraction of
     the horn-to-horn arc length of either horn end are left out of every QoI for the
     listed menisci. The horns are tied rigidly to fixed points, and the lateral
     posterior horn's kink concentrates compression at its base; those values reflect
     the attachment idealisation, not the discretization of the rest of the meniscus.
     Arc length is measured along each element's circumferential chord of the
     structured hex mesh (`biomech_sim_core.knee.meniscus`). Hex mesh topology gives
     this exactly; graph geodesics over mesh edges were tried first and are too
     distorted (zig-zag paths) to use. The table records `n_elements` (domain size)
     and `n_items` (elements used).
   - **Element counts** come from the result's domains. `MeshMeta.n_cells` also counts
     a mesh's boundary face cells, so it overstated hex counts by ~15-20%.
   - **Criterion:** the relative change to the next finer level,
     `|q_finer - q| / |q_finer|`, must be <= `tolerance` (5% by default) for every QoI.
     The relative difference to the finest level is also reported.
   - **Verdict:** the production level is `converged` or `not_converged`. The verdict is
     `not_assessed` if any FEBio run at any level did not terminate normally, if element
     counts don't increase from level to level, or if the production level is the finest.
   - **Outputs:** a long Parquet table (level x QoI x domain x time) and a JSON summary.
     The summary is also stored in the artifact's metadata, so the verdict can be queried
     in the catalog. A `CredibilityEvidence` record for the V&V40 discretization-error
     factor links to this activity.
4. **(Implemented by ADR-0015) `WorkflowRun.purpose`**, one of `production | verification |
   calibration | validation | exploratory`. Without it, the only way to find a study's
   convergence runs is the `workflow_name` suffix convention. That convention is fragile,
   and a rename breaks the queries. Implementing this means a model field, a
   `schema.sql` column with a CHECK, and a migration. Sub-workflows would set it in
   `register_run`.
5. **(Implemented 2026-12-01) Template scaffolding.** The copier question
   `mesh_convergence` (default yes) generates `workflows/mesh_convergence.smk` and
   `config/mesh_convergence.yaml`. The `.smk` is a template-owned shared file, kept
   identical to `knee_contact`'s by `tests/test_template.py`, so `copier update` delivers
   fixes. The config is the study's own, rendered for the chosen element types:
   - three levels around the production mesh (1.4 / 1.0 = production / 0.7 mm soft
     tissue);
   - bone shells scaled by `element_size`, tetrahedra (soft tissue and bone) by
     `max_size`;
   - horn exclusion only for hexahedral menisci;
   - the same QoIs as knee_contact.

   `tests/test_template.py` renders it for hex and tet studies and checks it against
   `MeshConvergenceParams` and kneemesh's settings. Calibration and validation
   sub-workflows are too study-specific to template now. They would start as stubs
   that call study code in `steps/`, the way `model_definition.py` does.

## Consequences
- Every sub-study's results trace back to the same subject, segmentation and B-rep
  artifacts as production. One lineage query answers "what does this correction affect?"
- If the production FE model changes (code or `febio` config), the convergence evidence
  is stale. Snakemake re-runs on a config change but not on a code change
  (`--forcerun build_febio_model`, as for production). Follow-up: flag credibility
  evidence whose model `code_ref`/commit differs from production's.
- Convergence studies are expensive: each hex8 level costs roughly 2-3 times the previous
  one, and every level is a full solve. The finest level dominates.
- `Lagrange strain` is added to the template's and knee_contact's `plot_variables`, so
  production results carry the default QoIs too.
- The criterion is a plain relative-change test. Not done yet: Richardson extrapolation /
  GCI (Roache; Celik et al. 2008) with an observed order of accuracy. This needs >= 3
  levels with a roughly constant refinement ratio, and it isn't meaningful when
  convergence oscillates, which contact problems often do. It can be added to the summary
  later, alongside the current test.
- Production QoI extraction (`steps.qoi`) does not apply the horn exclusion yet; if
  study QoIs should leave out the horns too, reuse `knee.meniscus.near_horns` there.
- Percentiles are taken over elements, not weighted by volume. That assumes element
  sizes are roughly uniform within a domain, which is true of kneemesh's hex meshes. If
  meshes get local refinement, add volume weighting (it needs element volumes from the
  mesh).
- Relative change is unreliable for values near zero, for example at a time point just
  after contact starts, where most of a domain is barely loaded. Choose comparison times
  under load. In knee_contact, t = 2.0 (end of compress, femur back at its original
  pose) gave 50-200% changes even for percentiles, so the comparison is at t = 3.0 only.
- Steps that only initialize the model need not converge, and shouldn't be judged.
  `baseline_time` subtracts each element's tensor at the load step's start, so the
  QoIs measure only the load step. In knee_contact, compress resolves the
  segmentations' overclosure (up to ~0.8 mm) by contact, and that squeeze depends on
  how the overlapping surfaces are faceted. The lateral meniscus's preload at t = 2.0
  fell 74 -> 26 N over the four levels, while the load step added 48-50 N at every
  level. With the baseline, both menisci are within 5% at the production mesh.
  Limitation: where the load step relaxes part of that preload, the increment
  carries the (unconverged) relaxed part. In knee_contact, the cartilage
  1st-principal stress increments (up to ~2 MPa, against absolute tension of
  0.05-0.3 MPa) are mostly that.
- Better still, start from geometry without overlap. knee_contact now uses kneemesh
  >= 0.2.4's B-rep overclosure removal and no distract step. Mesh optimization must
  then keep boundary nodes on the B-reps: with kneemesh's default `surface_deviation`
  (0.1 of the local edge) neighbouring meshes overlapped again by up to 0.13 mm; at
  0.01 they overlap by <= 0.05 mm (0.03 mm at production) with almost the same
  element quality. The menisci then start the load step unloaded at every level.
  Meniscal load shares converge (lateral 3.3 / 3.0 / 3.0 %, medial 6.4 / 6.4 / 6.5 %
  over the three finer levels), and 38 of 40 QoIs change <= 5% between the two finest
  levels.
- Every surface that is part of the solution should be refined with the levels,
  including rigid contact surfaces, so the levels scale the bone shells too. In
  knee_contact this was not what limited convergence: refining the shells changed the
  QoIs by at most 4% (0.2% median).
- Refinement should change one thing at a time. The first knee_contact levels coupled
  cartilage elements_through to the in-plane size (2, 2, 3, 4), and the production level
  changed the most at exactly the step where through-thickness refinement started. Now
  elements_through is fixed (4, production too) and only the in-plane size varies.
- **pyfebio >= 0.3.1 is required** (the `[febio]` extra pins it). In 0.3.0,
  `xplt.to_hdf5` failed on FEBio 4.13 plot files:
  - shell, beam and discrete domains have no name (`KeyError: 'name'` in `parse_mesh`);
  - state data was mapped to domains by part id instead of position, so element data
    could land on the wrong domain;
  - surface face lists were also written as HDF5 attributes, which overflow on large
    surfaces.
- **QoIs follow the tissue model, and contact pressure is one of them** (knee_contact,
  2026-11-24). For isotropic cartilage the QoIs are effective (von Mises) and 3rd
  principal stress and strain; for the fibre-reinforced menisci, 1st and 3rd
  principal. 1st principal tension in isotropic cartilage is small (0.04–0.35 MPa)
  and was the main reason earlier runs did not converge. Contact pressure is judged on
  each cartilage surface, measured over the contact patch only (1–13% of a surface's
  facets are in contact). The per-interface copies (below) are summed facet by facet
  (`sum_copies`), so it is the total pressure from both the other cartilage and the
  meniscus, as FEBio Studio shows it. That needs `two_pass`, because tibial cartilage
  is always the secondary surface. Meniscal surfaces are left out: only 65–80 of their
  facets are in contact at the production mesh, so p99 is one or two facets. Each
  metric names its own `regions`.
- **Near-zero values are left out before percentiles** (`thresholds` per variable, or a
  metric's own `threshold`; 2026-11-30). Unloaded regions are mostly near zero after
  the baseline is subtracted. In knee_contact, 70-86% of femoral cartilage elements
  were within 5% of zero, so whole-domain tails measured the loaded region's edge
  (e.g. p5 3rd principal stress -2.0 MPa over all elements, -5.9 MPa over loaded
  ones). The threshold is absolute, in the variable's unit (0.05 MPa, strain 0.001),
  not relative to the peak, because peaks do not converge.
  - With it, h0_7 passes with a worst change of 3.2% (4.8% before).
  - h1_0 still does not pass (worst 9.6%), but its failing QoIs moved to cartilage
    compression in the loaded tissue.
  - The viewer's robust colour range leaves out near-zero values the same way (1%
    of the largest value, or the QoI's own threshold).
- **Each contact interface has its own copy of its surfaces**
  (`<surface>@<other surface>`). FEBio writes a surface to the plot file once, with
  the contact pressure of only the first interface that uses it. With shared
  surfaces, the roughly 900 N of femoral–tibial cartilage contact was missing from
  the plot file, and the femoral cartilage pressure was its meniscus contact.

## Alternatives considered
- **A copier study per sub-study:** splits lineage and subjects across study ids (see
  Context). Rejected.
- **A first-class `SubStudy` / campaign table:** most of what it would hold is already in
  `WorkflowRun` (plus decision 4's `purpose`) and in V&V40 `ContextOfUse`. Revisit if a
  sub-study ever needs its own access control or release.
- **Rules added to the production Snakefile:** that Snakefile is template-owned and
  identical across studies. Optional V&V work would make every `rule all` heavier, and
  production and verification runs would share one `workflow_name`.
- **Snakemake `module`/`use rule` importing the production Snakefile:** that file's
  `configfile`, `onstart` and `CTX` would be imported with it. Redeclaring two short rules
  is simpler and easier to read.
