# ADR-0020: Grood & Suntay motion and loads in one analysis step

- **Status:** Proposed
- **Date:** 2026-12-04

## Context
- Wanted: rotations, translations, forces and moments of the knee in the Grood & Suntay
  (G&S) convention; what is not given is free. Passive flexion with varus and internal
  rotation free is a common use, sometimes to 90 degrees (then with less than 1000 N).
- knee_contact's chain of cylindrical joints did not work: prescribed values do not continue
  from one analysis step to the next, AUGLAG let the femur swing at first contact, and
  LAGMULT made the system singular. So it holds the rotations with plain rigid conditions and
  needs a displacement-controlled step before the load.
- FEBio 4.13 cannot mix prescribed and free rotations on one rigid body, so plain rigid
  conditions cannot do passive flexion with a fixed tibia.

## Decision
- `biomech_sim_core.grood_suntay.add_joint` (the owner's idea): **one analysis step**, the
  tibia fixed, a chain of three cylindrical joints with two ghost bodies, and two soft
  springs between the bones instead of the displacement-controlled step.
- The analysis step is divided into `Phase`s (load, settle, flex). A degree of freedom is
  prescribed in all phases or free in all of them.
- Soft springs: both ends at one point, on the flexion axis, 40 mm to each side of the femoral
  origin. They have no force in the imaged pose and do not resist flexion. Their stiffness
  can fade between phases (10 -> 0.01 N/mm), so that they hold the knee until contact and
  ligaments do, and then no longer matter.
- What the FEBio source and tests showed, and the joint is built around:
  - The joints are PENALTY, with fixed stiffnesses (1e5 N/mm, 1e9 N mm/rad). LAGMULT ignores
    all prescribed values and loads. AUGLAG started at pyfebio's default of 1 N/mm, and its
    stored force does not turn with the joint's axis.
  - Forces go to the femur directly, at its origin (its center of mass). A joint's force acts
    at two points that slide apart, which adds a false moment.
- Moments are couples on the femur. Translations are G&S's clinical ones, H . e_i; the joints'
  slides are calculated from them.
- What is not exact is listed in `JointPlan.approximations`: prescribed translations, and a
  force along e2, while rotations are free; translations along e1 or e3 alone with e2 not 0.
- FEBio: until a release has the fixes below, flexion runs need a patched build and stay
  drafts. Compression with the rotations held works with the official 4.13.

## FEBio's stiffness matrix
Two errors, in 4.13 and in the development branch on 2026-12-04. They do not change converged
results, only whether and how fast full Newton converges. Reports and patches are prepared.
- Nodes attached to a rigid body: the change of their moment as the body turns is missing.
  The knee is soft in rotation, so this term matters. In a test with identical springs, the
  measured convergence rate is exactly the one calculated from the missing term.
- Cylindrical joint: a term of size 2 sin(angle / 2) of the prescribed rotation.

## Evidence
- `tests/test_grood_suntay.py` solves two rigid bones joined by springs with FEBio: prescribed
  values are reached and free axes are in equilibrium, in any orientation of the model.
  It passes with the official FEBio (Broyden) and the patched one.
- knee_contact, coarsest mesh (h1_4), drafts outside the study:
  - Compression to 1000 N with the rotations held: the same settled position as the current
    two-step setup within 0.003 mm (springs of 0.01 N/mm), in 78 s instead of 120 s. Springs of
    1 N/mm are too stiff: AP is 0.47 mm short.
  - Passive flexion needs ligaments. Without them the knee turns internally or slides off once
    the springs fade. With those of pyfebio's `openknee_elastic` example it is stable.
  - Passive flexion to 30 degrees at 1000 N: 6 min and 378 iterations with the patched FEBio.
    The official 4.13 took 34 min and 2554 iterations, and stopped at 29.99 degrees.
  - Passive flexion to 90 degrees at 200 N, next finer mesh (h1_0), patched FEBio: 36 min and
    1577 iterations. On h1_4 it stopped at 68 degrees (57 at 1000 N), with contact points
    switching on and off; where both solved, the poses are the same within 0.02 mm.

## Consequences
+ The tibia and the meniscal horns stay fixed, and the model keeps the image's axes.
+ One solve, and no displacement-controlled step.
- A degree of freedom cannot be held first and released later. Give it a load that holds it,
  or use the springs.
- Phases in which nothing changes do not converge (the displacement norm is relative to 0).
- Needs a pyfebio with load curves on spring stiffnesses (after 0.3.2) if the springs fade.
- Studies adopt it by changing their own `model_definition.py`. `knee_contact` and the
  template did (2026-12-07): config `joint` (frame, phases, settings) replaces
  `grood_suntay`, `compression`, `distraction` and `steps`. Contact `global_pairs` became
  `pairs`, and placeholder ligaments were added (pyfebio's example, PCL prestretch 0.5). The
  mesh convergence replay now prescribes the femur's e1/e2 translations along the recorded
  path (`add_joint(translation_paths=...)`); it compares at t = 1.0 from the unloaded
  imaged pose.
- With ligaments, the settled pose under 1000 N changed (h1_4): AP -3.19 -> -0.22 mm,
  ML 0.69 -> 0.81 mm, axial -0.41 -> -0.37 mm. The ligaments now resist what only the
  menisci did before. Earlier record results are not comparable.
- The ligament stiffness ramps from 0 over the first phase (with prestretch > 1 they would
  pull at t = 0), which also needs the newer pyfebio.

## Alternatives considered
- Plain rigid conditions with the rotations shared between both bones: written and tested
  first. It needs no joints, but the tibia and the horns have to move, and passive flexion
  needs two or three solves to correct its errors. Removed in favour of this.
- All femoral rotations prescribed, and adjusted between solves until the moments match:
  more solves.
- Ligaments as rigid springs: their stiffness matrix is complete, but they also push, are
  linear, and would not help the cartilage, which carries most of the load.
