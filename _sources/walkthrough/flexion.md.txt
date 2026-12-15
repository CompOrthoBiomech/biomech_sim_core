# 5. Flexion to 90°

The flexion sub-workflow keeps everything of production (mesh, materials, ligaments,
contact, solver) and changes only the load case, in `config/flexion.yaml`. Its
section is deep-merged into production's `febio` settings, so the file holds nothing
but the differences.

```bash
uv run snakemake -s workflows/flexion.smk --profile profiles/remote --set-threads run_febio=24
```

It reuses production's segmentation, B-rep and mesh handles: a sub-workflow never
re-meshes what production already made ({doc}`../adr/0012-sub-studies-as-sub-workflows`).

## The load case

The joint is driven in Grood & Suntay coordinates, all in one FEBio analysis step
({doc}`../adr/0020-grood-suntay-in-one-step`). Three phases, given as data:

```yaml
joint:
  phases:
    - {name: load, rotation: {e1: 0}, force: {e3: -200.0}, spring: 10.0, time_steps: 10}
    - {name: settle, rotation: {e1: hold}, force: {e3: -200.0}, spring: 0.01, time_steps: 10}
    - {name: flex, rotation: {e1: 90}, force: {e3: -200.0}, time_steps: 90}
```

1. **load:** 200 N of compression along the tibial axis. Firm springs (10 N/mm) hold
   the otherwise free joint until contact and the ligaments take over.
2. **settle:** the springs fade to almost nothing at constant load.
3. **flex:** flexion from 0 to 90°, 1° per step, with varus-valgus, internal-external
   rotation and the medial-lateral and anterior-posterior translations free.

The joint layer turns the phases into FEBio load curves: a ramp for the force, the
flexion angle (in radians), the spring stiffness fading over the settle phase, and the
time-step limits that put a step at every degree. Those curves have many points, sampled
step by step at full precision, but every point comes from the three lines above.

200 N rather than production's 1000 N: 90° is where laxity is tested clinically, and
1000 N at 90° has not been tried yet.

## The result

The solve took 1 h 39 min on 24 threads and reached 90°.

```{figure} _images/flexion_pressure.png
:alt: 99th-percentile traction pressure on the medial and lateral tibial cartilage from 0 to 90 degrees. Medial rises from about 2 to a peak of 7.2 MPa near 67 degrees, then falls to 5.6; lateral stays between 2.4 and 3.4 MPa.

Medial pressure rises through flexion to a peak near 67°, while the lateral side stays
nearly flat.
```

Two caveats travel with these results. The mesh was verified in compression at full
extension, not in flexion. And contact smoothing (`smooth_aug`) is off here, because with
it the solve stalled at 57°; contact is therefore judged by traction pressure, which
changed only 1-4% with the setting, while FEBio's own contact pressure changed 9-15% and
spikes without it ({doc}`../adr/0023-traction-pressure-for-contact-qois`).

The flexion results go to their own results table, `knee_contact_flexion_qois`, so they
never mix with production's.
