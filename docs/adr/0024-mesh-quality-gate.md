# ADR-0024: Mesh quality gate in the meshing step

- **Status:** Accepted
- **Date:** 2026-12-14

## Context
kneemesh 0.2.7 grades hexahedral cartilage towards its perimeter (`perimeter_size`,
`perimeter_gradient`). A toy problem (rigid sphere on a cartilage disk, 2026-12-11)
showed the edge-loaded contact error is set by the absolute perimeter size, so a finer
rim (0.25 mm at h 0.7, gradient 0.2) would cut the worst edge-loaded error from 10.8%
to 7.3% for ~15% more hexes. Before adopting it, cartilage-only meshes of oks003 were
made over perimeter 0.2-0.35 mm x gradient 0.1-0.25 at h 0.7, with +/-0.01 probes,
and at the convergence levels (2026-12-13):

- The minimum scaled Jacobian is not a smooth function of the settings: a 0.01 mm
  change of `perimeter_size` moves the lateral tibial minimum between 0.40 and 0.62.
  Poor elements (< 0.3) come as single through-thickness columns of 4 hexes at
  scattered settings (e.g. perimeter 0.35 / gradient 0.25: 0.155).
- At h 1.4 (the coarsest level) 4 of 10 tibial meshes had elements < 0.3, including the
  configured level (perimeter 0.7, gradient 0.1: lateral tibial 0.22).
- The medial meniscus is 0.21-0.28 at every level, production included (its wedge
  shape), and solves and converges.

A local sensitivity analysis cannot steer away from poor elements, because there is
no trend to follow; only a check on each mesh can. Bad elements matter more to the
solve (inversion in trial iterates, as in the flexion stall) than the edge-loading
gain, so production stays at perimeter 0.35 / gradient 0.1.

## Decision
`steps.geometry.mesh` reads `min_scaled_jacobian` from its params (one number, or
numbers by kneemesh structure or section, the structure's own name first; structures
not named are not checked). It is recorded with the activity's parameters and removed
before the params reach kneemesh. If any element of a gated structure is below its
limit, the step raises `MeshQualityError` naming the structure, the count and the
minimum; that structure's mesh is stored with the failed activity
(`keep_on_failure`) so it can be inspected. The remedy is a small change of that
structure's sizes, noted in the config.

knee_contact gates `{cartilage: 0.3, femoral_cartilage: 0.3, meniscus: 0.2}`, and its
h1_4 level uses a tibial `perimeter_size` of 0.75 instead of 0.7 (lateral 0.64, medial
0.60). The template has the gate commented out (off by default).

## Consequences
- A poor mesh stops the workflow at meshing, minutes in, rather than in FEBio hours in.
- Sizes may need study-specific nudges; each is a recorded config change.
- Levels deep-merge into `kneemesh.mesh`, so a level may set its own limit.
- Tetrahedral meshes need their own limits; none is suggested yet.

## Alternatives considered
- **Choose grading settings that happen to pass on oks003:** works for one subject only.
- **Warn and continue:** a warning in a log is easily missed, and a bad element can
  fail or distort a solve.
- **Gate in kneemesh:** kneemesh produces the meshes; whether a mesh is acceptable
  depends on the study, so the threshold belongs in the study config. kneemesh
  could offer a retry with perturbed sizes later (it does since 0.2.8; see Update).
- **Finer perimeter (0.25 / 0.2) in production:** quality minima 0.40 / 0.50 / 0.38
  versus 0.57 / 0.62 / 0.41 now; the edge-loading gain matters only in rare poses.

## Update 2026-12-14: kneemesh retry (kneemesh 0.2.8)
kneemesh 0.2.8 (CompOrthoBiomech/kneemesh#1, #2) has a per-section
`min_scaled_jacobian` for hexahedral structures. Below it, kneemesh meshes the
structure again with that section's lengths scaled by 1.02, 0.98, 1.04, 0.96, 1.06,
0.94 in turn and keeps the first that passes; if none does it keeps the best, with a
warning. Uniform scaling by 2% cleared all four poor oks003 meshes found above.
Tetrahedra ignore it; their measure would be the smallest dihedral angle.

- Core requires kneemesh >= 0.2.8 and records the factor used, by structure, in
  `MeshMeta.size_factors` (empty: configured sizes).
- The step's gate stays: kneemesh keeps a poor mesh rather than fail, so the gate is
  what stops one reaching the solver. The two keys share a name but differ in place:
  the gate is top level in `kneemesh.mesh`, kneemesh's own is inside a section.
- A study opts in by setting the floor in its kneemesh sections; this changes the
  recorded mesh parameters, so the meshes and everything after them are made again.
