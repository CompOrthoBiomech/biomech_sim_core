"""FEBio adapter via pyfebio (github.com/febiosoftware/pyfebio): mesh -> model -> results.

Activities
----------
| step                | activity_type | inputs (role)                      | outputs                                         |
|---------------------|---------------|------------------------------------|-------------------------------------------------|
| build model         | model_build   | mesh ("mesh"), material params ... | .feb (model_definition / FEBIO_FEB)             |
| run FEBio           | simulation    | .feb ("model")                     | .xplt (simulation_result / FEBIO_XPLT), .log    |
| xplt -> hdf5        | conversion    | .xplt ("raw_result")               | .hdf5 (simulation_result / HDF5)                |
| fidelity check      | qc            | .xplt + .hdf5                      | report (other / JSON) - gates xplt eviction     |
| hdf5 -> vtkhdf      | conversion    | .hdf5                              | multiblock .vtkhdf for ParaView/trame           |
| extract QoIs        | postprocess   | .hdf5                              | rows appended to Delta tables                   |

Notes
-----
* **Model definition:** pyfebio's `Model` is a pydantic(-xml) tree, so the model
  parameters can be dumped to JSON and stored as Activity.parameters (queryable
  JSONB: "all runs with c1 > 5 in femoral cartilage") in addition to the .feb.
* **Units:** .feb has no units. Require a `UnitSystem` from the caller and put it on
  ModelDefinitionMeta and SimulationResultMeta.
* **Version:** FEBio binary version as a ToolVersion (prefer a pinned container
  image; record BIOMECH_SIM_CONTAINER_DIGEST). pyfebio's version is in packages.
* **Non-convergence** is a *successful* activity with
  `SimulationResultMeta(converged=False)` - a valid, queryable outcome.
* **Surface variables (contact pressure, gap, ...)**: pyfebio's HDF5 keeps them under
  `states/<n>/surface_data/<var>/<surface>`. When converting to VTKHDF, put them on
  per-surface blocks (same layout as kneemesh's `surfaces` blocks) rather than
  relying on FEBio's VTK export.
* **Raw .xplt retention:** see ADR-0010. Keep the .xplt until the fidelity check
  passes (not built yet). pyfebio >= 0.3.2 also converts rigid-body / connector
  (object) data; global variables, edge data, parts and facet sets are not converted.
"""
