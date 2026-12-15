# ADR-0023: Judge contact by the traction pressure recovered from the solid's stress

- **Status:** Accepted
- **Date:** 2026-12-11

## Context
knee_contact's mesh convergence study judged the cartilage contact surfaces by FEBio's
contact pressure, with the sliding-elastic `smooth_aug: 1`, which computes the augmented
Lagrange multipliers from projected stresses. Flexion to 90 deg stalls with it at
53-57 deg on every mesh tried, including the graded kneemesh 0.2.7 mesh, because each
failing step diverged from its first iterate. With `smooth_aug: 0` the graded h0_7 mesh
reaches 90 deg. FEBio's contact pressure depends on that setting, though. On the same
mesh at 0 and 53 deg, `smooth_aug` 1 vs 0 changed it by 9-15% RMS per cartilage surface,
and without smoothing it has spikes: at 90 deg the peak is 8.4 MPa against a 99th
percentile of 5.8. A convergence study run with one setting would then not hold for
results run with the other.

## Decision
Contact QoIs use the **traction pressure**: a derived surface variable,
`FebioResult.traction_pressure`, computed for each facet as p = -n . sigma . n. Here
sigma is the Cauchy `stress` of the element the facet is a face of, and n is the facet's
outward normal in the deformed configuration. It is set on the facets FEBio reports in
contact (nonzero contact pressure on any interface) and zero elsewhere. It is the normal
traction the solid carries, valid with or without friction. For frictionless contact the
tangential part of sigma n must vanish, and `tangential=True` reports it as a check.
`FieldMetric` accepts it as `variable: traction pressure` (location surface, one value
per facet, no `sum_copies`). It is computed from `stress` and `contact pressure`, which
must both be plotted. The dashboard lists it with the other surface variables. FEBio's
contact pressure stays in the tables as a reported QoI.

Evidence (knee_contact, 2026-12-11):

| check | traction pressure | FEBio contact pressure |
|---|---|---|
| change between `smooth_aug` 1 and 0, graded h0_7, cartilage | 1-4% RMS | 9-15% RMS |
| femoral vs tibial side, nearest facet, `smooth_aug` 0 | 8-12% (the meshes' own mismatch) | 15-55% |

- With `smooth_aug` 1 the two agree within 3-6% RMS and carry the same total force
  (within 1%).
- The tangential traction is 4-10% of p, so frictionless contact is satisfied.
- On the 2026-12-07/08 record convergence results, traction pressure converges at h0_7:
  2.6-3.1% RMS change to h0_5, 100% gamma pass rate.

## Consequences
- One contact QoI holds for both settings: production compression with
  `smooth_aug: 1` and flexion with `smooth_aug: 0`. The underlying solutions still
  differ slightly.
- It is an element average, so it stands for the outer element layer, not the surface
  itself, and cannot resolve a pressure gradient finer than one element.
- It is reliable on cartilage, not on the fibre-reinforced menisci: there it changed
  7-12% between settings and the tangential residual was 11-31%. Meniscal surfaces are
  not contact QoIs anyway.
- Computing it needs the mesh: `field_extremes` takes a `FebioResult` for it, and the
  verification step opens one only when a tail metric uses it.

## Alternatives considered
- **FEBio's contact pressure, smoothing on everywhere:** flexion does not converge.
- **FEBio's contact pressure, smoothing off everywhere:** spiky, so the convergence
  study would judge the spikes. It would also need the convergence study re-run.
- **FEBio's extrapolated `nodal stress` at the facet's nodes:** about the same as the
  element average for the element under the facet. Averaged over a domain's elements at
  each node, it flattened the peaks and agreed worse with FEBio's contact pressure
  (6-10% vs 3-5% RMS).
- **Mortar or potential contact:** unusable here (tested 2026-12-02).
