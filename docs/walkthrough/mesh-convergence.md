# 4. Is the mesh fine enough?

A result is only as good as its mesh. The mesh-convergence sub-workflow builds and
solves the same model at four mesh sizes and asks whether the production mesh's
fields still change when the mesh is refined. It is code verification in the sense
of ASME V&V40 ({doc}`../adr/0007-vv40-credibility`), and its own record run, so its
verdict can be cited.

```bash
uv run snakemake -s workflows/mesh_convergence.smk --profile profiles/remote \
    --set-threads 'run_febio=24 if "/h0_5/" in str(input) else 12'
```

## Four levels

`config/mesh_convergence.yaml` defines the levels as changes to the production mesh
settings. Each step scales the element size by about 1/√2, so the number of elements
about doubles per level:

| Level | Cartilage size | Meniscus size | Hexahedra | Solve |
|---|---|---|---|---|
| `h1_4` | 1.4 mm | 1.0 mm | 33,266 | 3 min |
| `h1_0` | 1.0 mm | 0.7 mm | 64,958 | 7 min |
| `h0_7` (production) | 0.7 mm | 0.5 mm | 139,414 | 9 min |
| `h0_5` | 0.5 mm | 0.35 mm | 297,804 | 17 min |

The sub-workflow reuses production's segmentation and B-rep handles, so only the meshes,
models and solves are new. The `h0_7` level is meshed again from production's B-reps
and settings, and has production's element counts.

## The criterion

Peak values are a poor test: they sit at contact edges and rigid attachments and grow
with refinement. Instead, each level's fields (cartilage effective and compressive
stress and strain, meniscal tensile and compressive stress and strain, cartilage
traction pressure) are interpolated onto the next finer mesh and compared point by
point with the *gamma index*, as in radiotherapy dose comparison: a point passes when
the two levels agree within 5% of the field's 99th percentile, or within a shift of
0.05 mm. A field passes when at least 95% of its volume (or area) passes
({doc}`../adr/0017-pointwise-field-convergence`,
{doc}`../adr/0021-gamma-pass-rate-as-convergence-criterion`).

The 0.05 mm comes from the model: the femur's free translations settle 0.0045 mm apart
between `h0_7` and `h0_5`, so fields are allowed to move by about that much, and no
more.

## The verdict

```text
mesh convergence knee001: converged (every assessed field has gamma <= 1 on >= 95%
of its compared volume at the next finer level (0.05 of p99 or 0.05 shift; lowest 95.6%))
```

```{figure} _images/convergence.png
:alt: Lowest gamma pass rate per tissue group at each level. Cartilage stress and strain and contact pressure pass from h1_0; the menisci only at h0_7, at 95.6%.

The cartilage fields pass from `h1_0` on, contact pressure almost everywhere; the
menisci set the mesh size. Their compressive stress passes at `h0_7` with 95.6%, so the
production mesh is converged, with little margin.
```

The full table (every field, region and level, with RMS changes and percentiles
reported alongside) is an artifact of the run, and the dashboard's convergence view
opens maps showing where two levels differ. The verdict and its criterion are in the
summary artifact's metadata, so a release that cites the production results can cite
the verification with them.
