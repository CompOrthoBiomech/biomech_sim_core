"""Read-side catalog queries for the dashboard and notebooks (ADR-0014): fuzzy search,
filters on metadata values, the study tree and lineage.

`Browser` works on an `InMemoryCatalog`, loaded from study spools or from
`PostgresCatalog.snapshot()` (ADR-0025). A Postgres-backed browser could later do the
same with SQL: `pg_trgm` `word_similarity` for `search` (see the trigram indexes in
`schema.sql`), and `upstream_artifacts()`/`downstream_artifacts()` for lineage.
`trigram_score` follows pg_trgm's tokenising, so both rank results alike.

Tree (node ids in brackets):

    study [study:<id>]
      workflow [workflow:<study>:<workflow name>]          e.g. knee_contact_mesh_convergence
        subject [subject:<study>:<workflow>:<subject>]     "(study level)" if none
          stage [stage:<study>:<workflow>:<subject>:<activity name>]
            artifact [artifact:<id>]                       newest first

An artifact is *current* when a study's handles point to it (`current` maps artifact
id -> handle label, e.g. "mesh_convergence/knee001/h0_5"); the others are superseded
by re-runs and are left out unless asked for.

Filters select artifacts by kind and by values in their metadata, e.g. every mesh whose
worst element is poor::

    browser.find("mesh", [Condition("quality.scaled_jacobian_min", "<", 0.3)])

A field is a dotted path into the artifact's metadata (`quality.scaled_jacobian_min`,
`solver.name`, `units.length`) or into its labels (`labels.<key>`); `Browser.fields`
lists the ones present. In PostgreSQL the same is a JSONB query on
`artifact.metadata`, e.g. `(metadata->'quality'->>'scaled_jacobian_min')::float < 0.3`.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from ..models import Activity, Artifact, run_standing
from .memory import InMemoryCatalog

NodeKind = Literal["study", "workflow", "subject", "stage", "artifact"]
Op = Literal["<", "<=", ">", ">=", "==", "!=", "contains"]
OPS: tuple[Op, ...] = ("<", "<=", ">", ">=", "==", "!=", "contains")
FieldType = Literal["number", "text", "bool"]
NO_SUBJECT = "(study level)"
NO_WORKFLOW = "(no workflow)"


def trigrams(text: str) -> set[str]:
    """pg_trgm's trigrams: lower-cased alphanumeric words, each padded with two spaces
    in front and one behind."""
    out: set[str] = set()
    for word in re.findall(r"[0-9a-z]+", text.lower()):
        padded = f"  {word} "
        out.update(padded[i : i + 3] for i in range(len(padded) - 2))
    return out


def trigram_score(query: str, text: str) -> float:
    """0..1 match of `query` in `text`, averaged over the query's terms (split on
    white space). A term found verbatim in the text scores 1. Otherwise it scores like
    pg_trgm `word_similarity`: the term's alphanumeric words are each matched to the
    best word of the text (1 if a substring, else Jaccard trigram similarity), and
    averaged. So "h0_5" scores 1 on "mesh_convergence/knee001/h0_5" but less on
    ".../h0_7", which only matches its "h0"."""
    lowered = text.lower()
    words = re.findall(r"[0-9a-z]+", lowered)
    terms = query.lower().split()
    if not terms or not words:
        return 0.0
    word_tris = [(w, trigrams(w)) for w in words]

    def word_score(q: str) -> float:
        tq, best = trigrams(q), 0.0
        for w, tw in word_tris:
            best = max(best, 1.0 if q in w else len(tq & tw) / len(tq | tw))
            if best == 1.0:
                break
        return best

    total = 0.0
    for term in terms:
        if term in lowered:
            total += 1.0
        elif parts := re.findall(r"[0-9a-z]+", term):
            total += sum(word_score(q) for q in parts) / len(parts)
    return total / len(terms)


@dataclass(frozen=True)
class Hit:
    node: str  # tree node id
    kind: NodeKind
    title: str
    detail: str
    score: float
    path: tuple[str, ...]  # node ids from the study down to `node`


@dataclass(frozen=True)
class Run:
    """One activity and what became of its outputs."""

    activity: Activity
    state: Literal["current", "superseded", "failed", "aborted", "running"]  # aborted: its workflow run was
    subject: str
    outputs: list[Artifact]
    current: int  # outputs the handles point to
    discarded: int  # outputs tombstoned
    standing: Literal["record", "draft"] = "draft"  # ADR-0015
    draft_reasons: tuple[str, ...] = ()
    outcome: str = ""  # how its workflow run ended, see `Browser.outcome`


@dataclass
class Node:
    id: str
    kind: NodeKind
    title: str
    children: list[Node] = field(default_factory=list)
    artifact: Artifact | None = None
    current: bool = False

    def as_item(self) -> dict[str, Any]:
        """A VTreeview item ({id, title, children})."""
        item: dict[str, Any] = {"id": self.id, "title": self.title}
        if self.children:
            item["children"] = [c.as_item() for c in self.children]
        return item

    def walk(self, path: tuple[str, ...] = ()) -> Iterator[tuple[Node, tuple[str, ...]]]:
        path = (*path, self.id)
        yield self, path
        for child in self.children:
            yield from child.walk(path)


@dataclass(frozen=True)
class Condition:
    """`field op value` on an artifact's metadata or labels (see the module docstring).
    Numbers compare as numbers; text compares exactly (`==`, `!=`), alphabetically
    (`<` ...) or by substring, ignoring case (`contains`). An artifact without the field
    never matches."""

    field: str
    op: Op
    value: float | str | bool

    def __post_init__(self) -> None:
        if self.op not in OPS:
            raise ValueError(f"unknown operator {self.op!r}; use one of {', '.join(OPS)}")

    def matches(self, artifact: Artifact) -> bool:
        v = field_value(artifact, self.field)
        if v is None or isinstance(v, (dict, list)):
            return False
        want = self.value
        if self.op == "contains":
            return str(want).lower() in str(v).lower()
        if isinstance(v, bool) or isinstance(want, bool):
            want = want if isinstance(want, bool) else str(want).strip().lower() in ("true", "yes", "1")
            return (v == want) if self.op == "==" else (v != want) if self.op == "!=" else False
        if isinstance(v, (int, float)):
            try:
                return _compare(float(v), self.op, float(want))
            except ValueError:
                return False
        return _compare(str(v), self.op, str(want))


def _compare[T: (float, str)](v: T, op: Op, want: T) -> bool:
    match op:
        case "<":
            return v < want
        case "<=":
            return v <= want
        case ">":
            return v > want
        case ">=":
            return v >= want
        case "==":
            return v == want
        case _:
            return v != want


def field_value(artifact: Artifact, path: str) -> Any:
    """The value at a dotted path into the artifact's metadata, or `labels.<key>`;
    None if absent."""
    if path.startswith("labels."):
        return artifact.labels.get(path.removeprefix("labels."))
    value: Any = artifact.metadata.model_dump(mode="json")
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _leaves(value: Any, prefix: str = "") -> Iterator[tuple[str, FieldType]]:
    """(dotted path, type) of the scalar leaves of JSON-like metadata; lists are skipped."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _leaves(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(value, bool):
        yield prefix, "bool"
    elif isinstance(value, (int, float)):
        yield prefix, "number"
    elif isinstance(value, str):
        yield prefix, "text"


class Browser:
    """Search, filters, tree and lineage over a catalog."""

    def __init__(self, catalog: InMemoryCatalog, current: Mapping[UUID, str] | None = None, running: Iterable[UUID] = ()) -> None:
        """`running`: workflow runs known to be alive. Any other run that promised an
        ending and has none was killed, so it counts as aborted (ADR-0019)."""
        self.catalog = catalog
        self.current = dict(current or {})
        self.running = set(running)
        self._failed_steps = Counter(a.workflow_run_id for a in catalog.activities.values() if a.status.value == "failed")
        self._runs = {r.id: r.workflow_name for r in catalog.workflow_runs.values()}

    # -- lookups ---------------------------------------------------------------------
    def artifact(self, artifact_id: UUID) -> Artifact:
        return self.catalog.get_artifact(artifact_id)

    def generated_by(self, artifact: Artifact) -> Activity | None:
        return None if artifact.generated_by is None else self.catalog.activities.get(artifact.generated_by)

    def workflow_of(self, artifact: Artifact) -> str:
        act = self.generated_by(artifact)
        return self._runs.get(act.workflow_run_id, NO_WORKFLOW) if act and act.workflow_run_id else NO_WORKFLOW

    def stage_of(self, artifact: Artifact) -> str:
        act = self.generated_by(artifact)
        return act.name if act else "ingest (primary)"

    def subject_name(self, artifact: Artifact) -> str:
        s = self.catalog.subjects.get(artifact.subject_id) if artifact.subject_id else None
        return s.pseudonym if s else NO_SUBJECT

    def upstream(self, artifact_id: UUID) -> list[Artifact]:
        return self._sorted(self.catalog.upstream(artifact_id))

    def downstream(self, artifact_id: UUID) -> list[Artifact]:
        return self._sorted(self.catalog.downstream(artifact_id))

    def run_workflow(self, activity: Activity) -> str:
        return self._runs.get(activity.workflow_run_id, NO_WORKFLOW) if activity.workflow_run_id else NO_WORKFLOW

    def run_subject(self, activity: Activity, outputs: list[Artifact] | None = None) -> str:
        """The subject a run was for: recorded on the activity, else its outputs'
        subject, else "(unknown)" (older failed runs without outputs)."""
        sid = activity.subject_id or next((a.subject_id for a in outputs or [] if a.subject_id), None)
        if sid is None:
            return NO_SUBJECT if outputs else "(unknown)"
        s = self.catalog.subjects.get(sid)
        return s.pseudonym if s else str(sid)

    def outcome(self, activity: Activity | None) -> str:
        """How the activity's workflow run ended (ADR-0019), the same for everything the run
        made: "completed", "completed with 2 failed steps", "failed", "aborted", "running",
        or "not recorded" (before ADR-0019, or outside a workflow run)."""
        run = self.catalog.workflow_runs.get(activity.workflow_run_id) if activity and activity.workflow_run_id else None
        if run is None or (run.outcome is None and not run.records_outcome):
            return "not recorded"
        if run.outcome is None:
            return "running" if run.id in self.running else "aborted"
        failed = self._failed_steps[run.id]
        if run.outcome == "completed" and failed:
            return f"completed with {failed} failed step{'s' if failed != 1 else ''}"
        return run.outcome

    def aborted_upstream(self, artifact: Artifact) -> list[Artifact]:
        """What it was made from that came out of an aborted run (it was resumed)."""
        return [a for a in self.upstream(artifact.id) if self.outcome(self.generated_by(a)) == "aborted"]

    def needed_activities(self) -> set[UUID]:
        """Activities the current artifacts depend on: those that made them or what they
        were made from."""
        ids = {a for a in self.current if a in self.catalog.artifacts}
        for a in list(ids):
            ids |= self.catalog.upstream(a)
        return {g for a in ids if (g := self.catalog.artifacts[a].generated_by) is not None}

    def runs(self, study_id: UUID, workflow: str | None = None, subject: str | None = None, stage: str | None = None) -> list[Run]:
        """Activities (runs) of a study, optionally of one workflow / subject / stage,
        newest first, each with its outputs and what became of them. A run whose
        subject is unknown (older failed runs) is included for any subject."""
        outputs: dict[UUID, list[Artifact]] = {}
        for a in self.catalog.artifacts.values():
            if a.generated_by is not None:
                outputs.setdefault(a.generated_by, []).append(a)
        out = []
        for act in self.catalog.activities.values():
            if act.study_id != study_id or (stage is not None and act.name != stage):
                continue
            if workflow is not None and self.run_workflow(act) != workflow:
                continue
            outs = sorted(outputs.get(act.id, []), key=lambda a: a.name)
            who = self.run_subject(act, outs)
            if subject is not None and who not in (subject, "(unknown)"):
                continue
            current = sum(a.id in self.current for a in outs)
            discarded = sum(a.id in self.catalog.tombstoned for a in outs)
            outcome = self.outcome(act)
            if act.status.value == "failed":
                state = "failed"
            elif outcome == "aborted":
                state = "aborted"
            elif act.status.value == "running":
                state = "running"
            else:
                state = "current" if current else "superseded"
            standing, reasons = run_standing(self.catalog.workflow_runs.get(act.workflow_run_id) if act.workflow_run_id else None)
            out.append(Run(act, state, who, outs, current, discarded, standing, tuple(reasons), outcome))
        return sorted(out, key=lambda r: r.activity.started_at, reverse=True)

    def _sorted(self, ids: Iterable[UUID]) -> list[Artifact]:
        return sorted((self.catalog.artifacts[i] for i in ids), key=lambda a: a.created_at)

    def label(self, artifact: Artifact) -> str:
        """Display name: name [format], then for current artifacts what their handle
        label adds below the subject (e.g. "h0_5" for "mesh_convergence/knee001/h0_5"),
        and for superseded ones the creation time."""
        fmt = artifact.format.value if hasattr(artifact.format, "value") else str(artifact.format)
        tag = self.current.get(artifact.id)
        if tag is None:
            discarded = " · discarded" if artifact.id in self.catalog.tombstoned else ""
            return f"{artifact.name} [{fmt}] · {artifact.created_at:%Y-%m-%d %H:%M}{discarded}"
        subject = self.subject_name(artifact)
        rest = tag.split(subject, 1)[-1].strip("/ ") if subject in tag else tag
        rest = re.sub(r"^(.*?) ?\(.*\)$", r"\1", rest)  # drop the handle key, e.g. "(xplt)"
        return f"{artifact.name} [{fmt}]" + (f" · {rest}" if rest else "")

    def standing(self, artifact: Artifact) -> tuple[Literal["record", "draft"], list[str]]:
        from .standing import artifact_standing

        return artifact_standing(self.catalog, artifact.id)

    def _visible(self, artifact: Artifact, superseded: bool, record_only: bool = False) -> bool:
        if record_only and self.standing(artifact)[0] != "record":
            return False
        if artifact.id in self.catalog.tombstoned:  # discarded: shown with the superseded ones
            return superseded
        return superseded or not self.current or artifact.id in self.current

    # -- tree ------------------------------------------------------------------------
    def tree(
        self,
        superseded: bool = False,
        studies: Iterable[UUID] | None = None,
        record_only: bool = False,
        artifacts: Iterable[UUID] | None = None,
    ) -> list[Node]:
        """The study tree (see the module docstring). Without `current` (no handles
        known) every artifact is shown. `studies` / `artifacts`: only these."""
        wanted = set(studies) if studies is not None else None
        only = set(artifacts) if artifacts is not None else None
        roots: dict[UUID, Node] = {}
        index: dict[str, Node] = {}

        def child(parent: Node, node_id: str, kind: NodeKind, title: str) -> Node:
            if node_id not in index:
                index[node_id] = Node(node_id, kind, title)
                parent.children.append(index[node_id])
            return index[node_id]

        for art in sorted(self.catalog.artifacts.values(), key=lambda a: a.created_at, reverse=True):
            if (wanted is not None and art.study_id not in wanted) or (only is not None and art.id not in only):
                continue
            if not self._visible(art, superseded, record_only):
                continue
            study = self.catalog.studies.get(art.study_id)
            if art.study_id not in roots:
                roots[art.study_id] = Node(f"study:{art.study_id}", "study", f"{study.slug} — {study.title}" if study else str(art.study_id))
            workflow, subject, stage = self.workflow_of(art), self.subject_name(art), self.stage_of(art)
            w = child(roots[art.study_id], f"workflow:{art.study_id}:{workflow}", "workflow", workflow)
            s = child(w, f"{w.id.replace('workflow:', 'subject:', 1)}:{subject}", "subject", subject)
            g = child(s, f"{s.id.replace('subject:', 'stage:', 1)}:{stage}", "stage", stage)
            g.children.append(Node(f"artifact:{art.id}", "artifact", self.label(art), artifact=art, current=art.id in self.current))
        for root in roots.values():
            _sort(root)
        return sorted(roots.values(), key=lambda n: n.title)

    # -- filters ---------------------------------------------------------------------
    def kinds(self, superseded: bool = False, record_only: bool = False) -> list[str]:
        """Artifact kinds present (e.g. "mesh", "simulation_result")."""
        return sorted({a.kind for a in self._shown(superseded, record_only)})

    def fields(self, kind: str | None = None, superseded: bool = False, record_only: bool = False) -> dict[str, FieldType]:
        """Filterable fields of the artifacts shown (of one kind, if given): dotted
        path -> type, sorted by path. A path with mixed types counts as text."""
        out: dict[str, FieldType] = {}
        for a in self._shown(superseded, record_only):
            if kind is not None and a.kind != kind:
                continue
            labels: list[tuple[str, FieldType]] = [(f"labels.{k}", "text") for k in a.labels]
            for path, t in [*_leaves(a.metadata.model_dump(mode="json")), *labels]:
                if path == "kind":
                    continue
                out[path] = t if out.get(path, t) == t else "text"
        return dict(sorted(out.items()))

    def find(
        self,
        kind: str | None = None,
        where: Iterable[Condition] = (),
        superseded: bool = False,
        record_only: bool = False,
    ) -> list[Artifact]:
        """Artifacts of `kind` (any, if None) meeting every condition, current ones only
        unless `superseded`. Ordered by the first numeric condition's value (lowest
        first for `<`/`<=`, highest first for `>`/`>=`), else newest first."""
        conds = list(where)
        out = [a for a in self._shown(superseded, record_only) if (kind is None or a.kind == kind) and all(c.matches(a) for c in conds)]
        out.sort(key=lambda a: a.created_at, reverse=True)
        for c in conds:
            if c.op in ("<", "<=", ">", ">=") and all(isinstance(field_value(a, c.field), (int, float)) for a in out):
                out.sort(key=lambda a: field_value(a, c.field), reverse=c.op in (">", ">="))
                break
        return out

    def _shown(self, superseded: bool, record_only: bool) -> Iterator[Artifact]:
        return (a for a in self.catalog.artifacts.values() if self._visible(a, superseded, record_only))

    # -- search ----------------------------------------------------------------------
    def search(
        self,
        query: str,
        limit: int = 50,
        threshold: float = 0.5,
        superseded: bool = False,
        record_only: bool = False,
        artifacts: Iterable[UUID] | None = None,
    ) -> list[Hit]:
        """Tree nodes matching `query`, best first. Each node is matched on its title and,
        for studies, subjects and artifacts, on their text fields and metadata.
        `artifacts`: search only the tree of these (e.g. a filter's matches)."""
        if not query.strip():
            return []
        texts = self._texts()
        hits = []
        for root in self.tree(superseded, record_only=record_only, artifacts=artifacts):
            for node, path in root.walk():
                text = " ".join([node.title, *texts.get(node.id, [])])
                score = trigram_score(query, text)
                if score >= threshold:
                    hits.append(Hit(node.id, node.kind, node.title, " / ".join(_titles(root, path[1:-1])), score, path))
        order = {"study": 0, "workflow": 1, "subject": 2, "stage": 3, "artifact": 4}
        hits.sort(key=lambda h: (-h.score, order[h.kind], h.title))
        return hits[:limit]

    def _texts(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for s in self.catalog.studies.values():
            out[f"study:{s.id}"] = [s.slug, s.title, *sorted(s.anatomical_regions)]
        for a in self.catalog.artifacts.values():
            out[f"artifact:{a.id}"] = [a.kind, *a.labels.keys(), *a.labels.values(), *_strings(a.metadata.model_dump(mode="json"))]
            if tag := self.current.get(a.id):
                out[f"artifact:{a.id}"].append(tag)
        return out


def _sort(node: Node) -> None:
    if node.kind != "stage":  # artifacts stay newest first
        node.children.sort(key=lambda n: n.title)
    for c in node.children:
        _sort(c)


def _titles(root: Node, ids: tuple[str, ...]) -> list[str]:
    titles, node = [], root
    for i in ids:
        node = next(c for c in node.children if c.id == i)
        titles.append(node.title)
    return [root.title.split(" — ")[0], *titles]


def _strings(value: Any) -> Iterator[str]:
    """String leaves of JSON-like metadata (e.g. solver name, modality)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


# -- pipeline graph ----------------------------------------------------------------------
@dataclass
class StageNode:
    name: str  # activity name
    activity_type: str
    runs: int = 0  # activities in scope (every run ever recorded: GC keeps the records)
    failed: int = 0
    current: int = 0  # runs that made an artifact the handles point to
    workflows: set[str] = field(default_factory=set)
    external: bool = False  # only feeds the scope (e.g. production's ingest used by a sub-study)
    first_run: datetime | None = None


@dataclass
class StageEdge:
    source: str
    target: str
    artifacts: set[str] = field(default_factory=set)  # names of the artifacts passed
    count: int = 0  # (producer activity, consumer activity) pairs


@dataclass
class StageGraph:
    """A study's pipeline at the level of stages (activity names). The provenance
    graph itself is acyclic (every iteration makes new artifacts), but its stages need
    not be: an optimisation loop (simulate -> evaluate -> update -> simulate) is a cycle
    here, and a stage using its own earlier output is a self-loop."""

    nodes: dict[str, StageNode]
    edges: list[StageEdge]


def stage_graph(browser: Browser, study_id: UUID, workflow: str | None = None, history: bool = True) -> StageGraph:
    """Stages of a study's activities (of one workflow, if given), with an edge A -> B
    when an activity of B used an artifact generated by an activity of A. Stages outside
    the scope that produced inputs are included as `external`. Without `history`, only the
    activities the current artifacts depend on; every activity ever recorded with it (also
    if there are no current artifacts)."""
    cat = browser.catalog
    current_runs = {cat.artifacts[a].generated_by for a in browser.current if a in cat.artifacts}
    needed = set() if history else browser.needed_activities()
    in_scope = [
        a
        for a in cat.activities.values()
        if a.study_id == study_id
        and (not needed or a.id in needed)
        and (workflow is None or (browser._runs.get(a.workflow_run_id, NO_WORKFLOW) if a.workflow_run_id else NO_WORKFLOW) == workflow)
    ]
    nodes: dict[str, StageNode] = {}
    for act in in_scope:
        n = nodes.setdefault(act.name, StageNode(act.name, act.activity_type))
        n.runs += 1
        n.failed += act.status.value == "failed"
        n.current += act.id in current_runs
        n.first_run = act.started_at if n.first_run is None else min(n.first_run, act.started_at)
        n.workflows.add(browser._runs.get(act.workflow_run_id, NO_WORKFLOW) if act.workflow_run_id else NO_WORKFLOW)
    edges: dict[tuple[str, str], StageEdge] = {}
    for act in in_scope:
        for usage in act.inputs:
            art = cat.artifacts.get(usage.artifact_id)
            producer = cat.activities.get(art.generated_by) if art and art.generated_by else None
            if art is None or producer is None:
                continue
            if producer.name not in nodes:
                nodes[producer.name] = StageNode(producer.name, producer.activity_type, external=True, first_run=producer.started_at)
            e = edges.setdefault((producer.name, act.name), StageEdge(producer.name, act.name))
            e.artifacts.add(art.name)
            e.count += 1
    return StageGraph(nodes, sorted(edges.values(), key=lambda e: (e.source, e.target)))
