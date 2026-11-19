"""Automatic capture of the software environment an activity runs in."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from collections.abc import Sequence
from importlib import metadata
from pathlib import Path

from ..models import GitState, SoftwareEnvironment, ToolVersion
from ..models.common import digest_bytes
from ..storage.base import hash_file


def _git(args: list[str], cwd: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, check=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip()


def capture_git(repo: Path | None = None) -> GitState | None:
    repo = Path(repo or Path.cwd())
    commit = _git(["rev-parse", "HEAD"], repo)
    if not commit:
        return None
    dirty = bool(_git(["status", "--porcelain", "--untracked-files=no"], repo))
    diff_digest = None
    if dirty:
        diff = _git(["diff", "HEAD"], repo) or ""
        diff_digest = digest_bytes(diff.encode())
    return GitState(
        repo_url=_git(["config", "--get", "remote.origin.url"], repo),
        commit=commit,
        dirty=dirty,
        diff_digest=diff_digest,
    )


def probe_tool(name: str, executable: str, version: str = "unknown") -> ToolVersion:
    """Identify an external executable by resolved path and content hash.

    `version` is whatever the caller knows (config, banner, log); the digest is the
    ground truth, so two runs with the same digest used the same binary.
    """
    resolved = shutil.which(executable) or executable
    path = Path(resolved)
    if not path.is_file():
        raise FileNotFoundError(f"{name}: executable not found: {executable}")
    digest, _ = hash_file(path.resolve())
    return ToolVersion(name=name, version=version, path=str(path.resolve()), digest=digest)


def capture_packages() -> dict[str, str]:
    pkgs: dict[str, str] = {}
    for dist in metadata.distributions():
        name = dist.metadata["Name"]
        if name:
            pkgs[name.lower()] = dist.version
    return dict(sorted(pkgs.items()))


def capture_environment(
    tools: Sequence[ToolVersion] = (), repo: Path | None = None
) -> SoftwareEnvironment:
    """Snapshot interpreter, packages, external tools, container, and git state.

    Container identity is read from env vars your container build should set:
      BIOMECH_SIM_CONTAINER_IMAGE   e.g. ghcr.io/comporthobiomech/febio:2026.11
      BIOMECH_SIM_CONTAINER_DIGEST  e.g. sha256:...  (from `docker buildx` / apptainer inspect)
    """
    image = os.environ.get("BIOMECH_SIM_CONTAINER_IMAGE") or os.environ.get("APPTAINER_CONTAINER")
    digest = os.environ.get("BIOMECH_SIM_CONTAINER_DIGEST")
    return SoftwareEnvironment(
        python_version=sys.version.split()[0],
        platform=platform.platform(),
        packages=capture_packages(),
        tools=list(tools),
        container_image=image,
        container_digest=digest,
        git=capture_git(repo),
    )
