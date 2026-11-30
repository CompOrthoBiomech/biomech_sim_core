"""Glue between workflow engines (Snakemake) and the provenance core. ADR-0009.

Handles
-------
Snakemake decides what to run from *files*; our data lives in the blob store and
catalog. Each step therefore writes a small **handle file** (JSON) as its
Snakemake output: the full, validated `Artifact` records it produced. The next
step reads the handle and calls `act.use(artifact)` to get the bytes.

  * Handles are tiny, so Snakemake's working directory stays small.
  * Handles carry everything a downstream step needs, so compute nodes never
    query the catalog (works with the write-only SpoolCatalog on Kamiak).
  * Deleting a handle just makes Snakemake re-run that step; the catalog keeps
    the full history either way.

Identity
--------
Studies, subjects and agents get *stable* UUIDs derived from their names
(`stable_uuid`), so every job - on any node, in any run - agrees on them
without a database lookup. One WorkflowRun id per `snakemake` invocation is
created in `onstart` and passed to jobs through the BIOMECH_SIM_WORKFLOW_RUN_ID
environment variable.

Production runs
---------------
With `provenance: {require_clean_tree: true}` in the config (the Kamiak profile
sets it), `register_run` refuses to start unless the workflow repo is a git
checkout with no uncommitted changes to tracked files *and* biomech_sim_core is
installed from a pinned source (not an editable/local-path override). Every
production run then traces back to exact commits of both.
"""

from __future__ import annotations

import getpass
import json
import os
from collections.abc import Iterable, Mapping, Sequence
from functools import cached_property
from importlib import metadata
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4, uuid5

from pydantic import Field

from .capture.environment import capture_git
from .capture.tracker import Tracker
from .catalog.spool import SpoolCatalog
from .models import Agent, AgentKind, Artifact, Study, Subject, ToolVersion, WorkflowRun
from .models.common import BioSimModel
from .models.provenance import GitState, RunPurpose
from .storage.local import LocalBlobStore

#: Namespace for name-derived ids. Never change it: ids would stop matching.
NAMESPACE = UUID("6f9c2b1e-5d3a-4c8e-9b7f-2a1d0e4c6b88")
RUN_ID_ENV = "BIOMECH_SIM_WORKFLOW_RUN_ID"


def stable_uuid(*parts: str) -> UUID:
    """Deterministic id from names, e.g. stable_uuid("subject", study_slug, "s0001")."""
    return uuid5(NAMESPACE, "/".join(parts))


def deep_merge(base: Mapping[str, Any], overrides: Mapping[str, Any]) -> dict[str, Any]:
    """`base` with `overrides` applied recursively: nested mappings merge key by key,
    anything else (scalars, lists) replaces the base value. Neither input is modified.
    E.g. one mesh-refinement level = deep_merge(config kneemesh.mesh, level overrides)."""
    out = dict(base)
    for key, value in overrides.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def workflow_run_id() -> UUID | None:
    """The current run's id, or None if this process isn't part of a registered run.

    Only `WorkflowContext.register_run()` (Snakemake `onstart`, main process) creates
    it; jobs inherit it through the environment (local and Slurm). A job that did
    not inherit it records no run rather than inventing an unregistered one.
    """
    value = os.environ.get(RUN_ID_ENV)
    return UUID(value) if value else None


class ArtifactHandle(BioSimModel):
    """Contents of a handle file: the artifacts one step produced, by key."""

    activity_id: UUID | None = None
    artifacts: dict[str, Artifact] = Field(default_factory=dict)

    def write(self, path: Path | str) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(self.model_dump_json(indent=2))
        tmp.replace(path)

    @classmethod
    def read(cls, path: Path | str) -> ArtifactHandle:
        return cls.model_validate_json(Path(path).read_bytes())

    def one(self, key: str) -> Artifact:
        try:
            return self.artifacts[key]
        except KeyError:
            raise KeyError(f"handle has no artifact {key!r}; has {sorted(self.artifacts)}") from None


class StorageConfig(BioSimModel):
    blob_root: Path
    spool_dir: Path
    delta_root: Path
    scratch_root: Path | None = None


class ProvenanceConfig(BioSimModel):
    require_clean_tree: bool = False
    #: Overrides the workflow's own purpose (ADR-0015), e.g.
    #: `--config provenance='{purpose: exploratory}'` for a try-out of the production
    #: Snakefile, so its outputs are drafts whatever the state of the code.
    purpose: RunPurpose | None = None


class UnpinnedCodeError(RuntimeError):
    """A production run was started from code that no commit pins down."""


def draft_reasons_for(git: GitState | None, local_core: str | None, purpose: str) -> list[str]:
    """Why a run with this code state and purpose is a draft (ADR-0015); [] = record.
    Decided from facts at the start of the run, so nobody has to remember to mark it."""
    reasons = []
    if git is None:
        reasons.append("not a git checkout")
    elif git.dirty:
        reasons.append("uncommitted changes")
    if local_core:
        reasons.append(f"biomech_sim_core from a local directory ({local_core})")
    if purpose == "exploratory":
        reasons.append("exploratory run")
    return reasons


def _local_core_install() -> str | None:
    """Where biomech_sim_core comes from, if it is a local directory (editable or a
    path source) rather than a git/index source that uv.lock pins."""
    try:
        text = metadata.distribution("biomech-sim-core").read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        return None
    if not text:
        return None
    info = json.loads(text)
    return info.get("url") if "dir_info" in info else None


class StudyConfig(BioSimModel):
    slug: str
    title: str
    irb_protocol: str | None = None
    anatomical_regions: frozenset[str] = frozenset({"knee"})
    facial_reidentification_reviewed: bool = False
    agreements: list[str] = Field(default_factory=list)


def _expand(p: Any) -> Any:
    return os.path.expandvars(os.path.expanduser(p)) if isinstance(p, str) else p


class WorkflowContext:
    """Everything a step needs to open tracked activities, built from the
    workflow config's `study` and `storage` sections."""

    def __init__(
        self,
        study: StudyConfig,
        storage: StorageConfig,
        workflow_name: str,
        repo: Path,
        provenance: ProvenanceConfig | None = None,
    ) -> None:
        self.study_cfg = study
        self.storage = storage
        self.provenance = provenance or ProvenanceConfig()
        self.workflow_name = workflow_name
        self.repo = repo
        self.study_id = stable_uuid("study", study.slug)
        self.username = getpass.getuser()
        self.agent_id = stable_uuid("agent", self.username)

    # Created lazily so parsing a Snakefile (incl. dry runs) touches no storage.
    @cached_property
    def store(self) -> LocalBlobStore:
        return LocalBlobStore(self.storage.blob_root)

    @cached_property
    def catalog(self) -> SpoolCatalog:
        return SpoolCatalog(self.storage.spool_dir)

    @classmethod
    def from_config(cls, config: Mapping[str, Any], workflow_name: str, repo: Path | str = ".") -> WorkflowContext:
        storage = StorageConfig.model_validate({k: _expand(v) for k, v in config["storage"].items()})
        provenance = ProvenanceConfig.model_validate(config.get("provenance") or {})
        return cls(StudyConfig.model_validate(config["study"]), storage, workflow_name, Path(repo), provenance)

    def subject_id(self, pseudonym: str) -> UUID:
        return stable_uuid("subject", self.study_cfg.slug, pseudonym)

    def register_run(self, subjects: Mapping[str, Mapping[str, Any]], purpose: RunPurpose = "production") -> UUID:
        """Spool the study, subjects, agent and WorkflowRun. Call once per invocation
        (Snakemake `onstart`). Idempotent on ingest: ids are stable.

        Raises UnpinnedCodeError before recording anything if
        `provenance.require_clean_tree` is set and the code isn't pinned."""
        git = capture_git(self.repo)
        if self.provenance.require_clean_tree:
            if git is None:
                raise UnpinnedCodeError(f"{self.repo} is not a git checkout; production runs must come from a commit")
            if git.dirty:
                raise UnpinnedCodeError(f"{self.repo} has uncommitted changes (git status); commit them before a production run")
            if local := _local_core_install():
                raise UnpinnedCodeError(
                    f"biomech_sim_core is installed from a local directory ({local}); "
                    "remove the path override in [tool.uv.sources] and `uv sync` before a production run"
                )
        purpose = self.provenance.purpose or purpose
        draft_reasons = draft_reasons_for(git, _local_core_install(), purpose)
        study = Study(id=self.study_id, **self.study_cfg.model_dump())
        self.catalog.add_study(study)  # validates head/neck policy before any work
        for pseudonym, info in subjects.items():
            self.catalog.add_subject(
                Subject(
                    id=self.subject_id(pseudonym),
                    study_id=self.study_id,
                    pseudonym=pseudonym,
                    attributes=dict(info.get("attributes", {})),
                    source=info.get("source_type", "human"),
                )
            )
        self.catalog.upsert_agent(Agent(id=self.agent_id, kind=AgentKind.PERSON, name=self.username, username=self.username))
        run_id = uuid4()
        os.environ[RUN_ID_ENV] = str(run_id)  # inherited by every job started after this
        run = WorkflowRun(
            id=run_id,
            study_id=self.study_id,
            engine="snakemake",
            workflow_name=self.workflow_name,
            workflow_version=(git.commit + ("-dirty" if git.dirty else "")) if git else None,
            purpose=purpose,
            draft_reasons=draft_reasons,
        )
        if draft_reasons:
            print(f"biomech_sim_core: this run is a DRAFT ({'; '.join(draft_reasons)}); its outputs cannot be cited (ADR-0015)")
        self.catalog.add_workflow_run(run)
        return run.id

    def tracker(self, tools: Sequence[ToolVersion] = ()) -> Tracker:
        return Tracker(
            self.catalog,
            self.store,
            self.study_id,
            agent_id=self.agent_id,
            workflow_run_id=workflow_run_id(),
            tools=tools,
            scratch_root=self.storage.scratch_root,
        )


def read_handles(paths: Iterable[Path | str]) -> list[ArtifactHandle]:
    return [ArtifactHandle.read(p) for p in paths]
