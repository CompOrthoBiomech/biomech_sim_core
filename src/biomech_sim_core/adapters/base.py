"""Solver adapter contract. One adapter per simulation engine keeps solver
specifics (version probing, input parsing, output conversion) out of the core.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from ..capture.tracker import ActivityContext
from ..models import Artifact, ModelDefinitionMeta, ToolVersion


class SolverAdapter(Protocol):
    name: str

    def tool_version(self) -> ToolVersion:
        """Probe the installed solver (binary/package) for an exact version."""
        ...

    def describe_model(self, path: Path) -> ModelDefinitionMeta:
        """Parse a model definition into metadata (units, materials, steps...)."""
        ...

    def run(self, act: ActivityContext, model: Artifact, **options: object) -> list[Artifact]:
        """Run inside an activity: `act.use(model)`, execute, `act.produce(...)` for
        raw results, logs, and converted outputs (e.g. xplt -> VTKHDF/Parquet)."""
        ...
