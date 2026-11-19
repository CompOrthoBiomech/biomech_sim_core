"""Adapter for Newton (GPU physics engine built on NVIDIA Warp) - future work.

Notes for when this is built:
  * GPU runs: capture CUDA driver/runtime, GPU model, and warp version as
    ToolVersion entries - results can differ across hardware.
  * Record RNG seeds and solver tolerances in Activity.parameters.
  * Prefer USD/scene description + pydantic config as model_definition artifacts.
"""
