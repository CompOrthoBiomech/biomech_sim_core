"""Runtime configuration (env vars prefixed BIOMECH_SIM_, or a .env file)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BIOMECH_SIM_", env_file=".env", extra="ignore")

    database_url: SecretStr | None = None  # postgresql://user:pass@host/biomech_sim
    blob_backend: Literal["local", "s3"] = "local"
    blob_root: Path = Path("./.biomech_sim/blobs")
    s3_bucket: str | None = None
    s3_endpoint: str | None = None
    delta_root: str = "./.biomech_sim/tables"  # local path or s3://bucket/tables
    scratch_root: Path | None = None  # e.g. $SCRATCH on HPC
    gc_grace_days: int = 7
