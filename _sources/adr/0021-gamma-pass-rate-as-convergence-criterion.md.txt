# ADR-0021: Gamma pass rate as the mesh convergence criterion; free solves without replay

- **Status:** Accepted (supersedes the "reported, not assessed" part of ADR-0017 item 9 and makes item 8's replay optional)
- **Date:** 2026-12-08

## Context
ADR-0017 judges each field by its pointwise RMS change to the next finer level and reports the
gamma index only as extra information. A pointwise RMS counts a field that is only slightly
displaced between meshes as error. This happens at contact-patch edges, where the gradients
are steep. In the 2026-12-07 record run (one-step joint, ligaments; ADR-0020), h0_7 failed at
8.1% (lateral meniscus, tensile stress, replayed), while 95.3-99.7% of every region's
compared volume had gamma <= 1.

Replay (ADR-0017 item 8) exists so that levels can be compared in the same pose. It costs one
solve per coarser level, and it cannot handle a body that rotates, so it rules out
convergence studies of flexion. With the ligaments the femur settles almost in the same
place on every mesh: 0.0045 mm from h0_5 at h0_7 (h1_0 0.010, h1_4 0.032 mm), against
0.044 mm before.

## Decision
1. **`criterion: gamma`** (`MeshConvergenceParams`; the default stays `rms`): an assessed
   rms metric passes when gamma <= 1 on at least `gamma.pass_rate` of its compared volume
   (area). knee_contact and the template use **95%**, radiotherapy's usual pass rate (the
   owner's choice), at **5% of the finest level's p99 or a 0.05 mm shift**. The RMS change
   and each metric's `tolerance` are still reported.
2. **The actual pass rate is reported:** every row has `gamma_pass_to_finer`, `criterion`
   and `margin` (<= 1 passes; for gamma it is (1 - pass) / (1 - pass_rate)). The summary
   gives each level's `min_gamma_pass_to_finer`, and the reason names it.
3. **Free solves are compared directly.** `free_bodies: {femur: [x, y]}` reports each
   level's settled translation from its own solve. Under the gamma criterion it is
   assessed: its change to the finer level must stay within `gamma.distance`, so a pose
   that does not converge still fails. Replay stays available (`replay`, not together
   with `free_bodies`), for poses that differ by more than the distance.
4. The gamma distance is not increased to absorb poses: it comes from the measured change
   of the settled position. A larger one hides mesh error near steep gradients. The
   closed-form gamma (local gradient) is also only valid for shifts well below the
   element size.

## Consequences
- knee_contact's record run (2026-12-07, same four free solves): **h0_7 converged**. The
  lowest pass rate is 96.3% (medial meniscus, compressive stress; RMS change 7.2%), and the
  femur's settled translation changes by 0.0045 mm. h1_0 (87.3%) and h1_4 (70.7%) do not
  converge, and the pass rates rise steadily with refinement. Free RMS changes are a
  little smaller than the replayed ones (worst 7.2% against 8.1%).
- A pass rate does not say how badly the failing volume fails. In December, 3-4% of the
  medial meniscus held 50-69% of the squared difference. The RMS change and the
  difference maps show this.
- One less solve per coarser level, and convergence studies of load cases with free
  rotations (flexion) become possible once the settled pose is extended to joint angles.
- `replay_force` is not meaningful with the one-step joint: it reads the femur's rigid
  force, not the joint's.

## Alternatives considered
- **Keep the RMS criterion, raise the meniscal tolerances:** it treats a displaced hot spot
  as error and keeps tuning tolerances after the fact.
- **Increase the gamma distance until replay is unnecessary:** it hides mesh error, and the
  closed-form gamma would need a true neighbourhood search.
