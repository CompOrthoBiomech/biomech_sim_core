"""Adapter for the lab's custom fast knee simulation framework (stub).

Since this is in-house Python, the cleanest integration is in-process:
  * tool_version: the package version + git commit (already in SoftwareEnvironment).
  * Define the framework's config as a pydantic model; store it as a JSON
    model_definition artifact so parameters are queryable via JSONB.
  * Emit kinematics/contact time series straight to Parquet/Delta.
"""
