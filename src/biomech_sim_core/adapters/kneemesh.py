"""Adapter for kneemesh (github.com/CompOrthoBiomech/kneemesh): segmentation -> mesh.

kneemesh already has pydantic configs (`kneemesh.config.BaseConfig` subclasses) and
three stages, which map 1:1 onto Activities:

| kneemesh stage                | activity_type | inputs (role)                     | outputs (kind / format)                         |
|-------------------------------|---------------|-----------------------------------|-------------------------------------------------|
| `run_assembly(LabelMapAssembly)` | segmentation  | single-label maps ("label:<name>") | multilabel map (segmentation / NRRD)            |
| `run_brep(LabelMapBrep)`      | geometry      | multilabel map ("segmentation")   | per structure: B-rep (cad / BREP) for menisci & cartilage; closed surface (surface / STL|VTP) for bones |
| `run_mesh(BrepMesh)`          | meshing       | B-reps/surfaces ("brep:<structure>") | per structure .vtu + assembled .vtkhdf (mesh) |

Integration rules
-----------------
1. **Parameters = the kneemesh config, minus paths.** Store
   `config.model_dump(mode="json", exclude=<path fields>)` as `Activity.parameters`.
   File paths are not provenance; the `act.use()` links are. Rewrite the config's
   input paths to the paths `act.use()` returns, and its output dir to `act.workdir`.
2. **Version** comes free: kneemesh is a Python dependency, so its version (and git
   commit, if installed from a checkout) is in `SoftwareEnvironment`. Also add
   gmsh/OCC versions as ToolVersion entries, since they decide the meshes.
3. **Mesh metadata:** populate `MeshMeta.quality` from the `scaled_jacobian` /
   `frobenius_aspect` cell arrays kneemesh writes; `node_sets` / `surface_sets` /
   `element_sets` from its set names; `structures` for assembled meshes.
   `min_scaled_jacobian` in the mesh params is the step's quality gate (ADR-0024),
   recorded with the parameters but not passed to kneemesh. kneemesh >= 0.2.8 has its
   own per-section `min_scaled_jacobian`: it re-meshes at lengths scaled by a few
   percent and keeps the best attempt, with a warning, if none passes; the factor
   (`Mesh.size_factor`) goes to `MeshMeta.size_factors`. The step's gate stays the
   hard stop.
4. **Frames:** kneemesh works in LPS physical space from SimpleITK (its
   anterior-horn logic depends on it). Record `CoordinateFrame(convention="LPS")`.
5. **GUI runs** (kneemesh-gui, trame): either wrap the GUI's job runner with a
   Tracker, or treat interactive sessions as exploratory and only register the
   final config re-run through the CLI/pipeline. The latter is simpler and keeps
   provenance trustworthy.

Sketch (API names to confirm against kneemesh):

    with tracker.activity("kneemesh_brep", "geometry", subject_id=sid,
                          parameters=cfg.model_dump(mode="json", exclude={...})) as act:
        seg_path = act.use(seg_artifact, role="segmentation")
        cfg = cfg.model_copy(update={"segmentation": seg_path, "output_directory": act.workdir})
        kneemesh.pipeline.run_brep(cfg)
        for structure, path in _discover_outputs(act.workdir):
            act.produce(path, name=f"{structure}_brep", format=FileFormat.BREP,
                        metadata=CadMeta(description=structure))
"""
