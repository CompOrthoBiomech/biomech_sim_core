"""The study dashboard (ADR-0014): fuzzy search, filters on metadata values, a study tree, artifact details and
lineage, and the 3-D result panel for HDF5 FEBio results.

    biomech-sim-dashboard <study root or folder of studies> ... [--server --port 8080]

Local mode: the provenance is loaded from each study's spool and blobs are read in
place from its blob store (e.g. on a mounted group share); only what is shown is read.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from trame.ui.vuetify3 import SinglePageWithDrawerLayout
from trame.widgets import html
from trame.widgets import vuetify3 as v3

from ..catalog.browse import OPS, Browser, Condition, Node, Run, field_value, stage_graph
from ..fields import difference_array
from ..models import Artifact
from .convergence import ConvergencePanel, is_convergence, load_convergence
from .graph import to_svg
from .preview import PreviewPanel, preview_kind, read_table, read_text
from .result_panel import ResultPanel
from .results import Studies
from .viewer import make_server
from .widgets import enable_static, hinted

_MAX_LINEAGE = 100
_MAX_RUNS = 200
#: Run state -> (colour, icon): dataviz status colours, always with icon + label.
_RUN_STATE = {
    "current": ("#0ca30c", "mdi-check-circle"),
    "superseded": ("#8a8984", "mdi-history"),
    "failed": ("#d03b3b", "mdi-alert-circle"),
    "aborted": ("#8a8984", "mdi-cancel"),
    "running": ("#fab219", "mdi-progress-clock"),
}


@dataclass(frozen=True)
class Scope:
    """A non-artifact selection: study, and optionally workflow, subject, stage."""

    study_id: UUID
    workflow: str | None = None
    subject: str | None = None
    stage: str | None = None


_MAX_MATCHES = 200  # filter matches listed (the tree shows them all)


def _number(value: str) -> float | str:
    try:
        return float(value)
    except ValueError:
        return value  # never matches a number; the user sees no results


_ICONS = {
    "study": "mdi-folder-account",
    "workflow": "mdi-sitemap",
    "subject": "mdi-account",
    "stage": "mdi-cog",
    "artifact": "mdi-file-outline",
}


def study_roots(paths: list[Path]) -> list[Path]:
    """Study roots among `paths`: a path with config/config.yaml, or a folder whose
    immediate subfolders are study roots (e.g. `workflows/`)."""
    out: list[Path] = []
    for p in paths:
        if (p / "config" / "config.yaml").is_file():
            out.append(p)
        elif p.is_dir():
            out.extend(sorted(c for c in p.iterdir() if (c / "config" / "config.yaml").is_file()))
    return out


class Dashboard:
    """The app. The main area (`main` in the state) shows, for the selection:

    * "result" - an HDF5 FEBio result in the 3-D result panel;
    * "preview" - a mesh or segmentation in the 3-D preview panel;
    * "convergence" - a mesh-convergence activity's QoI table;
    * "text" / "table" - a text file (log, .feb, JSON, YAML) / the head of a Parquet table;
    * "graph" - for a study, workflow, subject or stage: the pipeline graph;
    * "" - nothing (the details take the whole width).
    """

    def __init__(self, studies: Studies, server: Any = None) -> None:
        self.server = server or make_server()
        self.state = self.server.state
        self.studies = studies
        self.browser: Browser = studies.browser()
        self.panel = ResultPanel(self.server)
        self.preview = PreviewPanel(self.server)
        self.convergence = ConvergencePanel(self.server, self.open_qoi, self.open_difference)
        self._paths: dict[str, tuple[str, ...]] = {}
        self._nodes: dict[str, Node] = {}
        self._scope: Scope | None = None
        self._runs: list[Run] = []
        s = self.state
        s.update(
            {
                "query": "",
                "superseded": False,
                "record_only": False,
                "hits": [],
                # Filter: artifacts of a kind whose metadata meet every condition row
                # ({field, op, value}; incomplete rows are ignored).
                "filter_open": [],
                "filter_kind": None,
                "filter_rows": [{"field": None, "op": "<", "value": ""}],
                "filter_kinds": [],
                "filter_fields": [],
                "filter_n": -1,  # matches; -1: no filter
                "tree_items": [],
                "tree_opened": [],
                "tree_active": [],
                "selected": None,
                "detail": None,
                "detail_rows": [],
                "detail_params": "",
                "detail_metadata": "",
                "upstream": [],
                "downstream": [],
                "upstream_n": 0,
                "downstream_n": 0,
                "main": "",
                "detail_tab": "controls",
                "text": "",
                "text_note": "",
                "table_rows": [],
                "table_headers": [],
                "table_note": "",
                "graph_svg": "",
                "graph_title": "",
                "graph_vertical": True,
                "graph_history": False,  # only what the current results depend on
                "runs": [],
                "runs_n": 0,
                "runs_failed_n": 0,
                "runs_more": 0,
                "runs_summary": "",
                "runs_failed_only": False,  # long chains fit a tall panel at a readable size
                "back": None,  # {"node", "title"}: return to where a link came from
            }
        )
        s.change("query", "superseded", "record_only", "filter_kind")(lambda **_: self.refresh())
        s.change("graph_vertical", "graph_history")(lambda **_: self._show_scope(self._scope) if self.state.main == "graph" and self._scope else None)
        s.change("runs_failed_only")(lambda **_: self._list_runs())
        # An empty tree selection (e.g. a stage opened from the graph that has no tree
        # node) keeps what is shown.
        s.change("tree_active")(lambda tree_active, **_: self.select(tree_active[0]) if tree_active else None)
        self.server.trigger("pick_stage")(self.pick_stage)
        self.server.trigger("filter_row")(self.set_filter_row)
        self.server.controller.on_server_bind.add(self._bind_routes)
        self.refresh()
        self._build_ui()

    # -- tree and search -------------------------------------------------------------
    def refresh(self) -> None:
        """Rebuild the tree (only the studies with hits while searching, only the
        filter's matches while filtering) and the hits."""
        s = self.state
        superseded = bool(s.superseded)
        record_only = bool(s.record_only)
        b = self.browser
        s.filter_kinds = b.kinds(superseded, record_only)
        types = b.fields(s.filter_kind or None, superseded, record_only)
        s.filter_fields = [{"title": f, "value": f, "subtitle": t} for f, t in types.items()]
        conds = self._conditions(types)
        matches = b.find(s.filter_kind or None, conds, superseded, record_only) if s.filter_kind or conds else None
        ids = [a.id for a in matches] if matches is not None else None
        s.filter_n = -1 if matches is None else len(matches)
        hits = b.search(s.query or "", superseded=superseded, record_only=record_only, artifacts=ids) if s.query else []
        studies = {UUID(h.path[0].split(":", 1)[1]) for h in hits} if s.query else None
        tree = b.tree(superseded, studies, record_only=record_only, artifacts=ids)
        self._paths, self._nodes = {}, {}
        for root in tree:
            for node, path in root.walk():
                self._paths[node.id], self._nodes[node.id] = path, node
        s.tree_items = [_item(n) for n in tree]
        if s.query or matches is None:
            s.hits = [{"node": h.node, "title": h.title, "detail": h.detail, "icon": _ICONS[h.kind]} for h in hits]
        else:  # the filter's matches, in its order, with the values it tested
            s.hits = [self._match(a, conds) for a in matches[:_MAX_MATCHES]]
        if len(tree) == 1 and not s.tree_opened:
            s.tree_opened = [tree[0].id]

    def _conditions(self, types: Mapping[str, str]) -> list[Condition]:
        out = []
        for row in self.state.filter_rows or []:
            field, op, value = row.get("field"), row.get("op"), str(row.get("value") or "").strip()
            if field and op and value:
                out.append(Condition(field, op, value if types.get(field) != "number" else _number(value)))
        return out

    def _match(self, art: Artifact, conds: list[Condition]) -> dict[str, Any]:
        node = f"artifact:{art.id}"
        path = self._paths.get(node, ())
        where = " / ".join(self._nodes[i].title.split(" — ")[0] for i in path[:-1])
        values = " · ".join(f"{c.field.rsplit('.', 1)[-1]} {_short(field_value(art, c.field))}" for c in conds)
        return {
            "node": node,
            "title": self._nodes[node].title if node in self._nodes else art.name,
            "detail": " · ".join(x for x in (values, where) if x),
            "icon": _ICONS["artifact"],
        }

    def set_filter_row(self, index: int | None, key: str, value: Any = None) -> None:
        """Edit the filter's condition rows: key "field"/"op"/"value" of row `index`,
        "add" a row, or "remove" row `index`."""
        rows = [dict(r) for r in self.state.filter_rows or []]
        if key == "add":
            rows.append({"field": None, "op": "<", "value": ""})
        elif index is not None and 0 <= index < len(rows):
            if key == "remove":
                rows.pop(index)
            else:
                rows[index][key] = value
        self.state.filter_rows = rows or [{"field": None, "op": "<", "value": ""}]
        self.refresh()

    def clear_filter(self) -> None:
        self.state.update({"filter_kind": None, "filter_rows": [{"field": None, "op": "<", "value": ""}]})
        self.refresh()

    def reveal(self, node_id: str, back: dict[str, str] | None = None) -> None:
        """Open the tree down to a node and select it (turns on superseded artifacts if
        the node is one). `back`: where to offer to return to."""
        if not node_id:
            return
        if node_id not in self._paths and not self.state.superseded:
            self.state.superseded = True
            self.refresh()
        path = self._paths.get(node_id)
        if path is None:
            return
        self.state.tree_opened = sorted({*(self.state.tree_opened or []), *path[:-1]})
        self.state.tree_active = [node_id]
        self.select(node_id, back)

    # -- selection ---------------------------------------------------------------------
    def select(self, node_id: str | None, back: dict[str, str] | None = None) -> None:
        s = self.state
        if node_id == s.selected:
            return
        s.selected, s.back = node_id, back
        node = self._nodes.get(node_id or "")
        self._show("")
        if node is None:
            s.detail = None
            return
        if node.artifact is None:
            path = self._paths.get(node_id or "", ())
            titles = [self._nodes[i].title for i in path]
            scope = Scope(
                UUID(path[0].split(":", 1)[1]),
                titles[1] if len(titles) > 1 else None,
                titles[2] if len(titles) > 2 else None,
                titles[3] if len(titles) > 3 else None,
            )
            s.detail = {"title": node.title, "kind": node.kind, "icon": _ICONS[node.kind], "id": "", "download": False}
            s.detail_rows = [["children", str(len(node.children))], ["artifacts below", str(sum(1 for n, _ in node.walk() if n.artifact))]]
            self._show_scope(scope)
            return
        self._show_artifact(node.artifact)

    def _show(self, main: str) -> None:
        """Switch the main area; panels that are not shown let go of their data."""
        s = self.state
        if main != "result":
            self.panel.load(None)
        if main != "preview":
            self.preview.load(None)
        if main != "convergence":
            self.convergence.load(None)
        if main != "text":
            s.text = s.text_note = ""
        if main != "table":
            s.table_rows, s.table_headers, s.table_note = [], [], ""
        if main != "graph":
            s.graph_svg = ""
        s.main = main
        s.detail_tab = "controls" if main in ("result", "preview", "convergence") else "details"

    def _show_artifact(self, art: Artifact) -> None:
        s, b = self.state, self.browser
        act = b.generated_by(art)
        current = self.studies.current.get(art.id)
        present = self._store_has(art)
        s.detail = {
            "title": art.name,
            "kind": art.kind,
            "icon": _ICONS["artifact"],
            "current": current is not None,
            "draft": b.standing(art)[0] == "draft",
            "outcome": b.outcome(act),
            "id": str(art.id),
            "download": present,
        }
        rows = [
            ["kind / format", f"{art.kind} / {_value(art.format)}"],
            ["handle", current or "superseded"],
            ["workflow", b.workflow_of(art)],
            ["subject", b.subject_name(art)],
            ["created", f"{art.created_at:%Y-%m-%d %H:%M:%S %Z}"],
            ["size", _size(art.size_bytes)],
            ["digest", art.digest],
            ["phi level", _value(art.phi_level)],
            ["blob", "present" if present else "not in the store (evicted?)"],
        ]
        standing, reasons = b.standing(art)
        rows.insert(2, ["standing", "record (citable)" if standing == "record" else f"draft: {'; '.join(reasons)}"])
        rows.insert(3, ["workflow run", b.outcome(act)])
        if aborted := b.aborted_upstream(art):
            rows.insert(4, ["built on", f"{len(aborted)} artifact(s) of an aborted run (cannot be cited)"])
        if act is not None:
            took = (act.ended_at - act.started_at).total_seconds() if act.ended_at else None
            rows += [
                ["activity", f"{act.name} ({act.activity_type})"],
                ["status", _value(act.status) + (f" in {took:.1f} s" if took is not None else "")],
                ["code", act.code_ref or ""],
                ["host", act.host or ""],
            ]
            if act.error:
                rows.append(["error", act.error])
        s.detail_rows = rows
        s.detail_params = json.dumps(act.parameters, indent=1, default=str) if act and act.parameters else ""
        s.detail_metadata = json.dumps(art.metadata.model_dump(mode="json"), indent=1)
        up, down = b.upstream(art.id), b.downstream(art.id)
        s.upstream, s.downstream, s.upstream_n, s.downstream_n = self._refs(up), self._refs(down), len(up), len(down)
        if not present:
            return
        store = self.studies.stores[art.study_id]
        siblings = [a for a in self.studies.catalog.artifacts.values() if art.generated_by and a.generated_by == art.generated_by]
        if (entry := self.studies.result_entry(art)) is not None:
            self._show("result")
            self.panel.load(entry)
        elif is_convergence(art, {a.name for a in siblings}):
            self._show("convergence")
            self.convergence.load(load_convergence(siblings, store))
        elif (kind := preview_kind(art)) == "text":
            self._show("text")
            s.text, s.text_note = read_text(store.open(art.digest), art.size_bytes)
        elif kind == "table":
            self._show("table")
            rows, columns, s.table_note = read_table(store.local_path(art.digest))
            s.table_headers = [{"title": c, "key": c} for c in columns]
            s.table_rows = rows
        elif kind in ("mesh", "segmentation"):
            self._show("preview")
            self.preview.load(store.local_path(art.digest), art)

    def _show_scope(self, scope: Scope) -> None:
        """A study, workflow, subject or stage: its pipeline graph (the selected stage
        outlined) and its runs."""
        s = self.state
        self._scope = scope
        s.detail_params = s.detail_metadata = ""
        s.upstream, s.downstream, s.upstream_n, s.downstream_n = [], [], 0, 0
        graph = stage_graph(self.browser, scope.study_id, scope.workflow, history=bool(s.graph_history))
        self._show("graph")
        s.graph_svg = to_svg(graph, selected=scope.stage, vertical=bool(s.graph_vertical))
        study = self.studies.catalog.studies.get(scope.study_id)
        what = "every recorded run" if s.graph_history else "what the current results depend on"
        s.graph_title = f"{what}: pipeline of {scope.workflow or 'all workflows'} ({study.slug if study else scope.study_id})"
        self._runs = self.browser.runs(scope.study_id, scope.workflow, scope.subject, scope.stage)
        n = Counter(r.state for r in self._runs)
        drafts = sum(r.standing == "draft" for r in self._runs)
        s.runs_summary = (
            f"{len(self._runs)} runs: "
            + ", ".join(f"{n[k]} {k}" for k in ("current", "superseded", "failed", "aborted", "running") if n[k])
            + f" · {len(self._runs) - drafts} record, {drafts} draft"
        )
        s.runs_n, s.runs_failed_n = len(self._runs), n["failed"]
        self._list_runs()

    def _list_runs(self) -> None:
        """The runs shown (newest first; failed only if asked), at most _MAX_RUNS."""
        s = self.state
        runs = [r for r in getattr(self, "_runs", []) if not s.runs_failed_only or r.state == "failed"]
        s.runs = [self._run_item(r) for r in runs[:_MAX_RUNS]]
        s.runs_more = max(0, len(runs) - _MAX_RUNS)

    def _run_item(self, r: Run) -> dict[str, Any]:
        act = r.activity
        took = (act.ended_at - act.started_at).total_seconds() if act.ended_at else None
        colour, icon = _RUN_STATE[r.state]
        outputs = [
            {
                "node": f"artifact:{a.id}",
                "title": self.browser.label(a),
                "note": "current" if a.id in self.studies.current else "discarded" if a.id in self.studies.catalog.tombstoned else "superseded",
            }
            for a in r.outputs
        ]
        return {
            "id": str(act.id),
            "title": f"{act.started_at:%Y-%m-%d %H:%M} · {act.name}",
            "state": r.state,
            "colour": colour,
            "icon": icon,
            "subtitle": " · ".join(
                x
                for x in (
                    self.browser.run_workflow(act),
                    r.subject,
                    f"workflow run {r.outcome}" if r.outcome != "not recorded" else "",
                    act.host or "",
                    f"{took:.1f} s" if took is not None else "",
                    f"{r.discarded} output(s) discarded" if r.discarded else "",
                )
                if x
            ),
            "standing": r.standing,
            "draft_reasons": "; ".join(r.draft_reasons),
            "error": act.error or "",
            "params": json.dumps(act.parameters, indent=1, default=str) if act.parameters else "",
            "code": act.code_ref or "",
            "outputs": outputs,
        }

    def pick_stage(self, name: str | None) -> None:
        """A click on a stage in the graph: select that stage in the tree (under the
        selected workflow and subject if there is one). A stage with no artifacts in
        the tree (e.g. only failed runs) still shows its runs."""
        if not name:
            return
        path = self._paths.get(self.state.selected or "", ())
        # subject, then workflow; the whole study only if no workflow is selected (its
        # graph shows every workflow). Never another workflow's stage of the same name.
        scopes = [path[: min(len(path), 3)], path[:2]] if len(path) > 1 else [path[:1]]
        for scope in scopes:
            if not scope:
                continue
            for node, _ in self._nodes[scope[-1]].walk():
                if node.kind == "stage" and node.title == name:
                    self.reveal(node.id)
                    return
        current = getattr(self, "_scope", None)
        if current is None:
            return
        s = self.state
        s.selected, s.tree_active, s.back = f"stage-runs:{name}", [], None
        s.detail = {"title": name, "kind": "stage", "icon": _ICONS["stage"], "id": "", "download": False}
        s.detail_rows = [["in the tree", "no (no artifacts)"]]
        self._show_scope(Scope(current.study_id, current.workflow, current.subject, name))

    def open_qoi(self, row: dict[str, Any]) -> None:
        """From the convergence table: the production level's result, showing the QoI."""
        data = self.convergence.data
        if data is None:
            return
        production = data.summary.get("production_level")
        selected = self.state.selected
        candidates = {
            self.studies.current[a.id]: a
            for a in self.studies.catalog.artifacts.values()
            if a.id in self.studies.current
            and (data.subject is None or data.subject in self.studies.current[a.id])
            and self.studies.result_entry(a) is not None
        }
        # the solve that was compared: with replayed motion, <level>/replay
        target = next(
            (a for end in (f"/{production}/replay", f"/{production}") for label, a in candidates.items() if f"/{label}".endswith(end)), None
        )
        if target is None or selected is None:
            return
        back = {"node": selected, "title": "back to the convergence table"}
        self.reveal(f"artifact:{target.id}", back)
        variable = f"{row['location']}:{row['variable']}"
        change = f"; change to finer {row['change_label']}" if row["change_label"] else ""
        self.panel.focus(
            variable,
            row["measure"],
            float(row["time"]),
            None if row.get("baseline_time") is None else float(row["baseline_time"]),
            [row["region"]],
            label=f"QoI {row['metric']} · {row['region']} at t = {row['time']:g}"
            + (f", change since t = {row['baseline_time']:g}" if row.get("baseline_time") is not None else "")
            + f" ({production}){change}."
            + (
                f" Values with |v| < {row['threshold']:g} {row['unit']} are left out of the colour range, as of the QoI."
                if row.get("threshold")
                else ""
            )
            + " Horn exclusions, if configured, are not applied in this view.",
            near_zero=row.get("threshold"),
        )

    def open_difference(self, row: dict[str, Any]) -> None:
        """From the convergence table: where an rms QoI's production level differs from
        the next finer one, on the finest mesh."""
        data, selected = self.convergence.data, self.state.selected
        if data is None or data.differences is None or data.finer_level is None or selected is None:
            return
        production, finer = str(data.summary["production_level"]), data.finer_level
        array = difference_array("rel_diff", row["metric"], row["time_point"], production, finer)
        self.reveal(f"artifact:{data.differences.id}", {"node": selected, "title": "back to the convergence table"})
        self.preview.focus(
            row["region"].split("@")[0],
            f"cell:{array}",
            label=f"{row['metric']} · {row['region']} at t = {row['time']:g}: ({finer} - {production}) / RMS of {finer}, on the finest mesh. "
            f"Its weighted RMS is the QoI's change, {row['change_label'] or 'n/a'}. Grey: not compared (low values, excluded horns).",
        )

    def _refs(self, artifacts: list[Artifact]) -> list[dict[str, str]]:
        """Lineage entries, current artifacts first, then newest first; at most
        `_MAX_LINEAGE` (the panel title has the full count)."""
        ordered = sorted(artifacts, key=lambda a: (a.id not in self.studies.current, -a.created_at.timestamp()))
        refs = [_ref(self.browser, a, self.studies) for a in ordered[:_MAX_LINEAGE]]
        if len(ordered) > _MAX_LINEAGE:
            refs.append({"node": "", "title": f"… and {len(ordered) - _MAX_LINEAGE} more", "detail": "superseded re-runs, mostly"})
        return refs

    def _store_has(self, art: Artifact) -> bool:
        store = self.studies.stores.get(art.study_id)
        return store is not None and store.exists(art.digest)

    # -- downloads -----------------------------------------------------------------------
    def download_name(self, art: Artifact) -> str:
        """<name>__<handle label or digest prefix><suffix>, e.g.
        febio_result_hdf5__mesh_convergence-knee001-h0_5.hdf5."""
        label = self.studies.current.get(art.id)
        tag = re.sub(r"[^A-Za-z0-9_.-]+", "-", label).strip("-") if label else art.digest.split(":")[-1][:12]
        return f"{art.name}__{tag}{art.suffix or ''}"

    def _bind_routes(self, wslink_server: Any) -> None:
        """GET /download/<artifact id>: the artifact's bytes, for catalogued artifacts
        only (never an arbitrary path)."""
        from aiohttp import web

        async def download(request: web.Request) -> web.StreamResponse:
            try:
                art = self.studies.catalog.artifacts[UUID(request.match_info["artifact_id"])]
            except (KeyError, ValueError):
                raise web.HTTPNotFound() from None
            store = self.studies.stores.get(art.study_id)
            if store is None or not store.exists(art.digest):
                raise web.HTTPNotFound(text="blob not in the store (evicted?)")
            headers = {"Content-Disposition": f'attachment; filename="{self.download_name(art)}"'}
            return web.FileResponse(store.local_path(art.digest), headers=headers)

        wslink_server.app.router.add_get("/download/{artifact_id}", download)

    # -- layout ------------------------------------------------------------------------
    def _build_ui(self) -> None:
        enable_static(self.server)
        # Panel widths: set by dragging the splitters (dashboard.js); client-only, so a
        # drag sends nothing to the server, and remembered by the browser.
        self.state.update({"drawer_width": 440, "detail_width": 400})
        self.state.client_only("drawer_width", "detail_width")
        with SinglePageWithDrawerLayout(self.server) as layout:
            layout.title.set_text("biomech_sim")
            with layout.toolbar:
                v3.VSpacer()
                html.Div(f"{len(self.studies.roots)} studies (local mode)", classes="text-caption mx-4")
            with layout.drawer as drawer:
                drawer.width = ("drawer_width",)
                html.Div(classes="bms-splitter bms-splitter-drawer bms-width-drawer_width", title="Drag to resize")
                with v3.VContainer(classes="pa-2"):
                    v3.VTextField(
                        v_model=("query",),
                        label="Search studies, subjects, stages, artifacts",
                        prepend_inner_icon="mdi-magnify",
                        clearable=True,
                        density="compact",
                        hide_details=True,
                        debounce=300,
                    )
                    with html.Div(classes="d-flex flex-wrap", style="column-gap: 16px"):
                        v3.VSwitch(label="Show superseded artifacts", v_model=("superseded",), density="compact", hide_details=True)
                        v3.VSwitch(
                            label="Record runs only",
                            v_model=("record_only",),
                            density="compact",
                            hide_details=True,
                            title="Only outputs of record runs (clean, pinned code): what may be cited (ADR-0015)",
                        )
                    self._filter_ui()
                    with v3.VList(density="compact", v_if="hits.length", classes="mb-2", max_height=280, style="overflow-y: auto"):
                        v3.VListSubheader("{{ filter_n > hits.length && !query ? `first ${hits.length} of ${filter_n}` : hits.length }} matches")
                        v3.VListItem(
                            v_for="hit in hits",
                            key="hit.node",
                            title=("hit.title",),
                            subtitle=("hit.detail",),
                            prepend_icon=("hit.icon",),
                            click=(self.reveal, "[hit.node]"),
                        )
                    v3.VDivider(v_if="hits.length")
                    v3.VTreeview(
                        items=("tree_items",),
                        item_value="id",
                        item_title="title",
                        item_props=True,  # prependIcon per item
                        activatable=True,
                        activated=("tree_active",),
                        update_activated="tree_active = $event",
                        opened=("tree_opened",),
                        update_opened="tree_opened = $event",
                        density="compact",
                        open_on_click=False,
                    )
            # [details | splitter | main]. A plain flex row, not Vuetify's grid: the
            # details width is the user's (dragged), and min-width: 0 keeps wide content
            # (a .feb's long lines, the convergence table) scrolling inside its panel
            # instead of widening the page.
            with layout.content, html.Div(style="display: flex; height: calc(100vh - 64px); width: 100%; min-width: 0"):
                with (
                    html.Div(
                        style=("main ? `flex: 0 0 ${detail_width}px; width: ${detail_width}px; min-width: 0` : 'flex: 1 1 auto; min-width: 0'",),
                    ),
                    hinted(classes="pa-3"),
                    html.Div(style="min-width: 320px"),
                ):
                    self._details()
                html.Div(classes="bms-splitter bms-width-detail_width", v_show="main", title="Drag to resize")
                with html.Div(v_show="main", style="flex: 1 1 auto; min-width: 0; height: 100%"):
                    with html.Div(v_show="main == 'result'", style="width: 100%; height: 100%"):
                        self.panel.view()
                    with html.Div(v_show="main == 'preview'", style="width: 100%; height: 100%"):
                        self.preview.view()
                    with html.Div(v_if="main == 'convergence'", style="height: 100%"):
                        self.convergence.table()
                    with hinted(classes="pa-3", v_if="main == 'text'"):
                        html.Div("{{ text_note }}", v_if="text_note", classes="text-caption text-medium-emphasis mb-2")
                        html.Pre("{{ text }}", style="font-size: 12px; line-height: 1.35; white-space: pre; font-family: monospace")
                    with html.Div(v_if="main == 'table'", classes="pa-3"):
                        html.Div("{{ table_note }}", classes="text-caption text-medium-emphasis mb-2")
                        v3.VDataTable(
                            items=("table_rows",),
                            headers=("table_headers",),
                            density="compact",
                            items_per_page=50,
                            fixed_header=True,
                            height="calc(100vh - 200px)",
                        )
                    with html.Div(v_if="main == 'graph'", classes="bms-zoom-frame pa-2"):
                        with html.Div(classes="d-flex align-center"):
                            html.Div(
                                "{{ graph_title }} — click a stage to open it; scroll to zoom, drag to pan",
                                classes="text-caption text-medium-emphasis",
                            )
                            v3.VSpacer()
                            v3.VSwitch(
                                label="Full history",
                                v_model=("graph_history",),
                                density="compact",
                                hide_details=True,
                                classes="flex-grow-0 flex-shrink-0 mr-3 text-no-wrap",
                                title="Off: only the steps the current results depend on. On: every step ever recorded, "
                                "also failed, aborted and replaced ones",
                            )
                            v3.VBtn(
                                icon=("graph_vertical ? 'mdi-arrow-right-bold-box-outline' : 'mdi-arrow-down-bold-box-outline'",),
                                click="graph_vertical = !graph_vertical",
                                variant="text",
                                size="small",
                                density="comfortable",
                                title=("graph_vertical ? 'Lay out left to right' : 'Lay out top to bottom'",),
                            )
                            for action, icon, tip in (
                                ("fit", "mdi-fit-to-screen-outline", "Fit to view"),
                                ("out", "mdi-magnify-minus-outline", "Zoom out"),
                                ("in", "mdi-magnify-plus-outline", "Zoom in"),
                                ("actual", "mdi-numeric-1-box-outline", "Actual size"),
                            ):
                                # dashboard.js acts on .bms-zoom-btn.bms-zoom-<action>
                                with html.Span(classes=f"bms-zoom-btn bms-zoom-{action}", title=tip):
                                    v3.VBtn(icon=icon, variant="text", size="small", density="comfortable")
                        html.Div(
                            v_html=("graph_svg",),
                            classes="bms-zoom",
                            click="trigger('pick_stage', [($event.target.closest('[data-stage]') || {getAttribute: () => null}).getAttribute('data-stage')])",
                        )

    def _filter_ui(self) -> None:
        """Filter by kind and metadata values, e.g. meshes with quality.scaled_jacobian_min < 0.3."""
        with (
            v3.VExpansionPanels(v_model=("filter_open",), multiple=True, variant="accordion", classes="my-2"),
            v3.VExpansionPanel(value="filter"),
        ):
            v3.VExpansionPanelTitle(
                "{{ filter_n < 0 ? 'Filter by kind and metadata' : `Filter: ${filter_n} artifact${filter_n === 1 ? '' : 's'}` }}",
                classes="text-body-2",
            )
            with v3.VExpansionPanelText():
                v3.VSelect(
                    v_model=("filter_kind",),
                    items=("filter_kinds",),
                    label="Kind",
                    clearable=True,
                    density="compact",
                    hide_details=True,
                    classes="mb-2",
                )
                # One condition per row: the field on its own line (paths are long), then
                # the operator, the value and a remove button.
                with html.Div(v_for="(row, i) in filter_rows", key="i", classes="mb-2"):
                    v3.VAutocomplete(
                        model_value=("row.field",),
                        update_modelValue="trigger('filter_row', [i, 'field', $event])",
                        items=("filter_fields",),
                        item_props=True,
                        label="Field",
                        clearable=True,
                        density="compact",
                        hide_details=True,
                        classes="mb-1",
                    )
                    with html.Div(classes="d-flex align-center", style="gap: 4px"):
                        v3.VSelect(
                            model_value=("row.op",),
                            update_modelValue="trigger('filter_row', [i, 'op', $event])",
                            items=("filter_ops", list(OPS)),
                            density="compact",
                            hide_details=True,
                            style="flex: 0 0 120px",
                        )
                        v3.VTextField(
                            model_value=("row.value",),
                            update_modelValue="trigger('filter_row', [i, 'value', $event])",
                            label="Value",
                            density="compact",
                            hide_details=True,
                            debounce=400,
                            style="flex: 1 1 0; min-width: 0",
                        )
                        v3.VBtn(
                            icon="mdi-close",
                            variant="text",
                            size="small",
                            density="comfortable",
                            title="Remove this condition",
                            click="trigger('filter_row', [i, 'remove'])",
                        )
                with html.Div(classes="d-flex"):
                    v3.VBtn(
                        "And ...",
                        prepend_icon="mdi-plus",
                        variant="text",
                        size="small",
                        click="trigger('filter_row', [null, 'add'])",
                        title="Add a condition; an artifact must meet all of them",
                    )
                    v3.VSpacer()
                    v3.VBtn("Clear", variant="text", size="small", click=self.clear_filter, disabled=("filter_n < 0",))
                html.Div(
                    "Numbers compare as numbers (< 0.3); text exactly (==) or by part (contains). Matches are listed worst first for < and >.",
                    classes="text-caption text-medium-emphasis mt-1",
                )

    def _details(self) -> None:
        """The details column: title (+ download), the panel's controls, the details."""
        html.Div("Search or pick something in the tree.", v_if="!detail", classes="text-medium-emphasis")
        v3.VBtn(
            "{{ back.title }}",
            v_if="back",
            prepend_icon="mdi-arrow-left",
            variant="text",
            size="small",
            click=(self.reveal, "[back.node]"),
            classes="mb-1 px-1",
        )
        # Title row: the download link first, so it is never the part that is cut off.
        with html.Div(v_if="detail", classes="d-flex align-center flex-wrap mb-1", style="gap: 4px"):
            v3.VIcon("{{ detail.icon }}")
            html.Span("{{ detail.title }}", classes="text-h6", style="overflow-wrap: anywhere; min-width: 0")
            v3.VChip("current", v_if="detail.current", color="success", size="small")
            v3.VChip("draft", v_if="detail.draft", size="small", variant="outlined", title="Not citable: see 'standing' in Details (ADR-0015)")
            v3.VChip(
                "aborted run",
                v_if="detail.outcome == 'aborted'",
                color="error",
                size="small",
                variant="outlined",
                title="Its workflow run was stopped or killed: nothing it made is used or citable (ADR-0019)",
            )
            # A plain <a download>: trame's VBtn drops `download`, and clicking a plain
            # link starts a navigation, which closes the app's websocket.
            with html.A(
                v_if="detail.download",
                href=("'download/' + detail.id",),
                download=True,
                title="Download",
                classes="v-btn v-btn--icon v-btn--size-small v-btn--variant-text",
            ):
                v3.VIcon("mdi-download")
        with v3.VTabs(
            v_model=("detail_tab",),
            v_if="main == 'result' || main == 'preview' || main == 'convergence'",
            density="compact",
            classes="mb-2",
        ):
            v3.VTab("{{ main == 'convergence' ? 'Convergence' : 'View' }}", value="controls")
            v3.VTab("Details", value="details")
        with html.Div(v_show="detail_tab == 'controls'"):
            with html.Div(v_show="main == 'result'"):
                self.panel.controls()
            with html.Div(v_show="main == 'preview'"):
                self.preview.controls()
            with html.Div(v_show="main == 'convergence'"):
                self.convergence.summary()
        with html.Div(v_if="runs_n && main == 'graph'", classes="mt-3"):
            with html.Div(classes="d-flex align-center flex-wrap", style="gap: 8px"):
                html.Span("Runs", classes="text-subtitle-1 font-weight-medium")
                html.Span("{{ runs_summary }}", classes="text-caption text-medium-emphasis")
            v3.VSwitch(
                label=("`Failed only (${runs_failed_n})`",),
                v_model=("runs_failed_only",),
                disabled=("!runs_failed_n",),
                density="compact",
                hide_details=True,
            )
            html.Div(
                "Every run stays on record; GC only evicts the files of discarded outputs.",
                classes="text-caption text-medium-emphasis mb-1",
            )
            with v3.VExpansionPanels(variant="accordion"), v3.VExpansionPanel(v_for="r in runs", key="r.id"):
                with v3.VExpansionPanelTitle():
                    v3.VIcon("{{ r.icon }}", color=("r.colour",), size="small", classes="mr-2")
                    with html.Div(style="min-width: 0"):
                        with html.Div(classes="text-body-2"):
                            html.Span("{{ r.title }} — {{ r.state }}")
                            v3.VChip("draft", v_if="r.standing == 'draft'", size="x-small", variant="outlined", classes="ml-1")
                            v3.VChip("record", v_else=True, size="x-small", color="primary", variant="tonal", classes="ml-1")
                        html.Div("{{ r.subtitle }}", classes="text-caption text-medium-emphasis")
                with v3.VExpansionPanelText():
                    html.Pre(
                        "{{ r.error }}",
                        v_if="r.error",
                        classes="text-caption mb-2 pa-2",
                        style="white-space: pre-wrap; background: #fdecea; border-radius: 4px",
                    )
                    html.Div("draft: {{ r.draft_reasons }}", v_if="r.draft_reasons", classes="text-caption")
                    html.Div("code: {{ r.code }}", v_if="r.code", classes="text-caption")
                    html.Div("No outputs recorded.", v_if="!r.outputs.length", classes="text-caption text-medium-emphasis")
                    with v3.VList(density="compact", v_if="r.outputs.length"):
                        v3.VListItem(
                            v_for="o in r.outputs",
                            key="o.node",
                            title=("o.title",),
                            subtitle=("o.note",),
                            click=(self.reveal, "[o.node]"),
                        )
                    html.Pre("{{ r.params }}", v_if="r.params", style="font-size: 11px; white-space: pre-wrap")
            html.Div("… and {{ runs_more }} older runs", v_if="runs_more", classes="text-caption text-medium-emphasis mt-1")
        with html.Div(v_if="detail", v_show="detail_tab == 'details'"):
            with v3.VTable(density="compact"), html.Tbody(), html.Tr(v_for="row in detail_rows", key="row[0]"):
                html.Td("{{ row[0] }}", classes="text-medium-emphasis", style="width: 8em")
                html.Td("{{ row[1] }}", style="overflow-wrap: anywhere")
            with v3.VExpansionPanels(multiple=True, variant="accordion", classes="mt-2"):
                _lineage("Upstream (made from)", "upstream", self.reveal)
                _lineage("Downstream (used by)", "downstream", self.reveal)
                with v3.VExpansionPanel(v_if="detail_params", title="Activity parameters"), v3.VExpansionPanelText():
                    html.Pre("{{ detail_params }}", style="font-size: 12px; white-space: pre-wrap")
                with v3.VExpansionPanel(v_if="detail_metadata", title="Metadata"), v3.VExpansionPanelText():
                    html.Pre("{{ detail_metadata }}", style="font-size: 12px; white-space: pre-wrap")


def _lineage(title: str, key: str, reveal: Any) -> None:
    with v3.VExpansionPanel(v_if=f"{key}.length"):
        v3.VExpansionPanelTitle(f"{title}: {{{{ {key}_n }}}}")
        with v3.VExpansionPanelText(), v3.VList(density="compact"):
            v3.VListItem(
                v_for=f"a in {key}",
                key="a.node",
                title=("a.title",),
                subtitle=("a.detail",),
                click=(reveal, "[a.node]"),
            )


def _item(node: Node) -> dict[str, Any]:
    item = node.as_item()
    _decorate(item, node)
    return item


def _decorate(item: dict[str, Any], node: Node) -> None:
    item["prependIcon"] = _ICONS[node.kind]
    for child_item, child in zip(item.get("children", []), node.children, strict=True):
        _decorate(child_item, child)


def _ref(b: Browser, art: Artifact, studies: Studies) -> dict[str, str]:
    return {
        "node": f"artifact:{art.id}",
        "title": b.label(art),
        "detail": f"{b.workflow_of(art)} / {b.subject_name(art)} / {b.stage_of(art)}" + ("" if art.id in studies.current else " (superseded)"),
    }


def _value(v: Any) -> str:
    return str(getattr(v, "value", v))


def _short(v: Any) -> str:
    """A value for a one-line list: floats to 4 significant digits."""
    return f"{v:.4g}" if isinstance(v, float) else _value(v)


def _size(n: int) -> str:
    size = float(n)
    for unit in ("B", "kB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def main() -> None:
    server = make_server()
    server.cli.add_argument("studies", nargs="*", default=["."], help="study roots, or folders of study roots")
    args, _ = server.cli.parse_known_args()
    roots = study_roots([Path(p).resolve() for p in args.studies])
    if not roots:
        raise SystemExit(f"no study roots (config/config.yaml) in {args.studies}")
    started = datetime.now()
    studies = Studies.load(list(roots))
    print(f"loaded {len(roots)} studies, {len(studies.catalog.artifacts)} artifacts in {(datetime.now() - started).total_seconds():.2f} s")
    Dashboard(studies, server)
    server.start()


if __name__ == "__main__":
    main()
