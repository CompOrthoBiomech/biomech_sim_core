"""The study dashboard (ADR-0014): fuzzy search, a study tree, artifact details and
lineage, and the 3-D result panel for HDF5 FEBio results.

    biomech-sim-dashboard <study root or folder of studies> ... [--server --port 8080]

Local mode: the provenance is loaded from each study's spool and blobs are read in
place from its blob store (e.g. on the CougShare mount); only what is shown is read.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from trame.ui.vuetify3 import SinglePageWithDrawerLayout
from trame.widgets import html
from trame.widgets import vuetify3 as v3

from ..catalog.browse import Browser, Node
from ..models import Artifact
from .result_panel import ResultPanel
from .results import Studies
from .viewer import make_server

_MAX_LINEAGE = 100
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
    def __init__(self, studies: Studies, server: Any = None) -> None:
        self.server = server or make_server()
        self.state = self.server.state
        self.studies = studies
        self.browser: Browser = studies.browser()
        self.panel = ResultPanel(self.server)
        self._paths: dict[str, tuple[str, ...]] = {}
        self._nodes: dict[str, Node] = {}
        s = self.state
        s.update(
            {
                "query": "",
                "superseded": False,
                "hits": [],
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
                "viewable": False,
                "detail_tab": "view",
            }
        )
        s.change("query", "superseded")(lambda **_: self.refresh())
        s.change("tree_active")(lambda tree_active, **_: self.select(tree_active[0] if tree_active else None))
        self.refresh()
        self._build_ui()

    # -- tree and search -------------------------------------------------------------
    def refresh(self) -> None:
        """Rebuild the tree (only the studies with hits while searching) and the hits."""
        s = self.state
        superseded = bool(s.superseded)
        hits = self.browser.search(s.query or "", superseded=superseded) if s.query else []
        studies = {UUID(h.path[0].split(":", 1)[1]) for h in hits} if s.query else None
        tree = self.browser.tree(superseded, studies)
        self._paths, self._nodes = {}, {}
        for root in tree:
            for node, path in root.walk():
                self._paths[node.id], self._nodes[node.id] = path, node
        s.tree_items = [_item(n) for n in tree]
        s.hits = [{"node": h.node, "title": h.title, "detail": h.detail, "icon": _ICONS[h.kind]} for h in hits]
        if len(tree) == 1 and not s.tree_opened:
            s.tree_opened = [tree[0].id]

    def reveal(self, node_id: str) -> None:
        """Open the tree down to a node and select it (turns on superseded artifacts if
        the node is one)."""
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
        self.select(node_id)

    # -- details ---------------------------------------------------------------------
    def select(self, node_id: str | None) -> None:
        s = self.state
        if node_id == s.selected:
            return
        s.selected = node_id
        node = self._nodes.get(node_id or "")
        if node is None:
            s.detail, s.viewable = None, False
            self.panel.load(None)
            return
        if node.artifact is None:
            s.detail = {"title": node.title, "kind": node.kind, "icon": _ICONS[node.kind]}
            s.detail_rows = [["children", str(len(node.children))], ["artifacts below", str(sum(1 for n, _ in node.walk() if n.artifact))]]
            s.detail_params = s.detail_metadata = ""
            s.upstream = s.downstream = []
            s.viewable = False
            self.panel.load(None)
            return
        self._show_artifact(node.artifact)

    def _show_artifact(self, art: Artifact) -> None:
        s, b = self.state, self.browser
        act = b.generated_by(art)
        current = self.studies.current.get(art.id)
        s.detail = {"title": f"{art.name}", "kind": art.kind, "icon": _ICONS["artifact"], "current": current is not None}
        rows = [
            ["kind / format", f"{art.kind} / {_value(art.format)}"],
            ["handle", current or "superseded"],
            ["workflow", b.workflow_of(art)],
            ["subject", b.subject_name(art)],
            ["created", f"{art.created_at:%Y-%m-%d %H:%M:%S %Z}"],
            ["size", _size(art.size_bytes)],
            ["digest", art.digest],
            ["phi level", _value(art.phi_level)],
            ["blob", "present" if self._store_has(art) else "not in the store (evicted?)"],
        ]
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
        entry = self.studies.result_entry(art)
        s.viewable = entry is not None
        self.panel.load(entry)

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

    # -- layout ------------------------------------------------------------------------
    def _build_ui(self) -> None:
        with SinglePageWithDrawerLayout(self.server) as layout:
            layout.title.set_text("biomech_sim")
            with layout.toolbar:
                v3.VSpacer()
                html.Div(f"{len(self.studies.roots)} studies (local mode)", classes="text-caption mx-4")
            with layout.drawer as drawer:
                drawer.width = 440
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
                    v3.VSwitch(label="Show superseded artifacts", v_model=("superseded",), density="compact", hide_details=True)
                    with v3.VList(density="compact", v_if="hits.length", classes="mb-2", max_height=280, style="overflow-y: auto"):
                        v3.VListSubheader("{{ hits.length }} matches")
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
            with layout.content, v3.VContainer(fluid=True, classes="pa-0 fill-height"), v3.VRow(no_gutters=True, classes="fill-height"):
                with v3.VCol(cols=("viewable ? 4 : 12",), style="height: calc(100vh - 64px); overflow-y: auto", classes="pa-3"):
                    html.Div("Search or pick something in the tree.", v_if="!detail", classes="text-medium-emphasis")
                    with v3.VCardTitle(v_if="detail", classes="d-flex align-center px-0"):
                        v3.VIcon("{{ detail.icon }}", classes="mr-2")
                        html.Span("{{ detail.title }}")
                        v3.VChip("current", v_if="detail.current", color="success", size="small", classes="ml-2")
                    with v3.VTabs(v_model=("detail_tab",), v_show="viewable", density="compact", classes="mb-2"):
                        v3.VTab("View", value="view")
                        v3.VTab("Details", value="details")
                    with html.Div(v_show="viewable && detail_tab == 'view'"):
                        self.panel.controls()
                    with html.Div(v_if="detail", v_show="!viewable || detail_tab == 'details'"):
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
                with v3.VCol(cols=8, v_show="viewable", classes="fill-height"):
                    self.panel.view()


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
