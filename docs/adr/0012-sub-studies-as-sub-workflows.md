# ADR-0012: Sub-studies (mesh convergence, calibration, validation) as sub-workflows of one study

- **Status:** Proposed. Decisions 1-3 are implemented. Decisions 4-5 wait for the owner's review.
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
4. **(Proposed) `WorkflowRun.purpose`**, one of `production | verification |
   calibration | validation | exploratory`. Without it, the only way to find a study's
   convergence runs is the `workflow_name` suffix convention. That convention is fragile,
   and a rename breaks the queries. Implementing this means a model field, a
   `schema.sql` column with a CHECK, and a migration. Sub-workflows would set it in
   `register_run`.
5. **(Proposed) Template scaffolding.** Add copier questions such as "include a mesh
   convergence sub-workflow?" that generate `workflows/mesh_convergence.smk` and
   `config/mesh_convergence.yaml`. The `.smk` would be a template-owned shared file, kept
   identical to `knee_contact`'s by `tests/test_template.py`, so `copier update` delivers
   fixes. Calibration and validation sub-workflows are too study-specific to template now.
   They would start as stubs that call study code in `steps/`, the way
   `model_definition.py` does.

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
- Percentiles are taken over elements, not weighted by volume. That assumes element
  sizes are roughly uniform within a domain, which is true of kneemesh's hex meshes. If
  meshes get local refinement, add volume weighting (it needs element volumes from the
  mesh).
- Relative change is unreliable for values near zero, for example at a time point just
  after contact starts, where most of a domain is barely loaded. Choose comparison times
  under load. In knee_contact, t = 2.0 (end of compress, femur back at its original
  pose) gave 50-200% changes even for percentiles, so the comparison is at t = 3.0 only.
- Every surface that is part of the solution must be refined with the levels, including
  rigid contact surfaces. In knee_contact, with the bone shells fixed at the production
  mesh, the lateral meniscus (which bears directly on the tibia shell) kept changing by
  15-25% between the two finest levels. The levels now scale the bone shells too.
- **Blocker found while implementing (pyfebio 0.3.0, not this repo):** `xplt.to_hdf5`
  fails on FEBio 4.13 plot files:
  - domain headers have no `PLT_DOM_NAME` (`KeyError: 'name'` in `parse_mesh`);
  - surface attributes are written with `if key != "surfaces"` where `"faces"` is meant,
    which overflows the HDF5 attribute header on large surfaces.

  Until pyfebio is fixed, `xplt_to_hdf5`, and so QoI extraction and mesh convergence,
  fails for knee_contact results.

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
