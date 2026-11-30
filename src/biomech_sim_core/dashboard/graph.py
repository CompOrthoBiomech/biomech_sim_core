"""Draw a pipeline `StageGraph` (catalog.browse) as SVG, left to right.

A small layered layout, no Graphviz needed (it would be a system dependency on every
machine the dashboard runs on):

1. Cycles are broken by a depth-first search from the stages in the order they first
   ran; the edges that close a loop (*feedback* edges, e.g. "update parameters ->
   simulate" in an optimisation) are drawn as dashed arcs below the graph, and a stage
   that uses its own output gets a loop on top.
2. Every other edge points right: a stage's column is the longest path to it.
3. Within a column, stages are ordered by the mean row of their neighbours (a few
   sweeps), which keeps crossings low for pipeline-sized graphs.

Stages are coloured by phase (3 validated categorical slots + grey), with the type
written on the node, so colour is never the only cue. Each node has
`data-stage="<name>"` for click handling, and nodes and edges have `<title>` tooltips.
"""

from __future__ import annotations

from dataclasses import dataclass
from html import escape

from ..catalog.browse import StageGraph

#: Phase -> (label, colour). Categorical slots 1-3 of the dataviz reference palette
#: (validated all-pairs, light surface); "other" is neutral grey.
PHASES = {
    "data": ("data & geometry", "#2a78d6"),
    "model": ("model & simulation", "#eb6834"),
    "vv": ("verification, validation, calibration", "#1baf7a"),
    "other": ("other / outside this workflow", "#8a8984"),
}
_PHASE_OF = {
    "ingest": "data",
    "deidentification": "data",
    "segmentation": "data",
    "geometry": "data",
    "meshing": "data",
    "model_build": "model",
    "simulation": "model",
    "conversion": "model",
    "postprocess": "model",
    "analysis": "model",
    "qc": "vv",
    "verification": "vv",
    "validation": "vv",
    "calibration": "vv",
}
_INK, _INK_2, _SURFACE, _FAILED = "#0b0b0b", "#52514e", "#fcfcfb", "#c0392b"
_H, _GAP_X, _GAP_Y, _PAD = 46, 70, 22, 24
_GAP_V, _GAP_ROW = 44, 28  # vertical layout: between ranks, between stages in a rank


@dataclass
class Placed:
    x: float
    y: float
    w: float


def phase(activity_type: str, external: bool = False) -> str:
    return "other" if external else _PHASE_OF.get(activity_type, "other")


def layout(graph: StageGraph, order: list[str] | None = None, vertical: bool = False) -> tuple[dict[str, Placed], set[tuple[str, str]]]:
    """Positions of the stages, and the feedback edges (those drawn as loops back).
    `order`: stage names in DFS order (default: the order they first ran). Ranks run
    left to right, or top to bottom if `vertical` (long chains then fit a tall
    viewport at a readable size)."""
    names = order or sorted(graph.nodes, key=lambda n: (graph.nodes[n].first_run is None, graph.nodes[n].first_run or 0, n))
    names = [n for n in names if n in graph.nodes] + sorted(set(graph.nodes) - set(names))
    out: dict[str, list[str]] = {n: [] for n in names}
    for e in graph.edges:
        if e.source != e.target:
            out[e.source].append(e.target)
    for targets in out.values():
        targets.sort(key=names.index)

    feedback: set[tuple[str, str]] = set()
    state: dict[str, int] = {}  # 1 on the stack, 2 done
    for root in names:
        if root in state:
            continue
        stack = [(root, iter(out[root]))]
        state[root] = 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                state[node] = 2
                stack.pop()
            elif state.get(nxt) == 1:
                feedback.add((node, nxt))
            elif nxt not in state:
                state[nxt] = 1
                stack.append((nxt, iter(out[nxt])))

    forward = [(e.source, e.target) for e in graph.edges if e.source != e.target and (e.source, e.target) not in feedback]
    layer = {n: 0 for n in names}
    for _ in names:  # longest path (the forward edges are acyclic)
        changed = False
        for s, t in forward:
            if layer[t] < layer[s] + 1:
                layer[t], changed = layer[s] + 1, True
        if not changed:
            break
    columns: dict[int, list[str]] = {}
    for n in names:
        columns.setdefault(layer[n], []).append(n)
    for sweep in range(6):  # barycenter ordering, alternating directions
        rows = {n: i for col in columns.values() for i, n in enumerate(col)}
        for c in sorted(columns, reverse=sweep % 2 == 1):
            neighbours = {
                n: [rows[s] for s, t in forward if t == n] if sweep % 2 == 0 else [rows[t] for s, t in forward if s == n] for n in columns[c]
            }
            columns[c].sort(key=lambda n: (sum(neighbours[n]) / len(neighbours[n]) if neighbours[n] else rows[n], rows[n]))

    widths = {n: _width(graph, n) for n in names}
    placed: dict[str, Placed] = {}
    if vertical:
        row_w = {c: sum(widths[n] for n in col) + _GAP_ROW * (len(col) - 1) for c, col in columns.items()}
        widest = max(row_w.values()) if row_w else 0
        for c in sorted(columns):
            x = _PAD + (widest - row_w[c]) / 2
            for n in columns[c]:
                placed[n] = Placed(x, _PAD + c * (_H + _GAP_V), widths[n])
                x += widths[n] + _GAP_ROW
        return placed, feedback
    col_w = {c: max(widths[n] for n in col) for c, col in columns.items()}
    tallest = max(len(col) for col in columns.values()) if columns else 0
    x = _PAD
    for c in sorted(columns):
        col = columns[c]
        top = _PAD + 40 + (tallest - len(col)) * (_H + _GAP_Y) / 2  # 40: room for self-loops
        for i, n in enumerate(col):
            placed[n] = Placed(x + (col_w[c] - widths[n]) / 2, top + i * (_H + _GAP_Y), widths[n])
        x += col_w[c] + _GAP_X
    return placed, feedback


def _width(graph: StageGraph, name: str) -> float:
    n = graph.nodes[name]
    failed = 6.4 * len(f"⚠ {n.failed} failed") + 14 if n.failed else 0
    return max(110.0, 7.6 * len(name) + 28, 6.4 * len(_subtitle(n)) + 28 + failed)


def _subtitle(n) -> str:
    """e.g. "simulation · 1 current / 23 runs": the run that made the current result,
    of all runs on record (GC evicts files, never the records of runs)."""
    if n.external:
        return f"{n.activity_type} · other workflow"
    runs = f"{n.runs} run{'s' if n.runs != 1 else ''}"
    return f"{n.activity_type} · {n.current} current / {runs}" if n.current != n.runs else f"{n.activity_type} · {runs}"


def to_svg(graph: StageGraph, order: list[str] | None = None, selected: str | None = None, vertical: bool = False) -> str:
    """The graph as an SVG document, a legend on top. Its viewBox is the whole drawing
    (the dashboard's pan/zoom starts from it: "fit")."""
    if not graph.nodes:
        return '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="40" viewBox="0 0 300 40"><text x="10" y="25">No activities.</text></svg>'
    placed, feedback = layout(graph, order, vertical)
    n_back = len(feedback)
    right = max(p.x + p.w for p in placed.values())
    bottom = max(p.y for p in placed.values()) + _H
    if vertical:  # loops run up a lane each on the right; self-loops stick out right
        width = right + 40 + 16 * n_back + _PAD
        height = bottom + _PAD
    else:  # loops run along the bottom; self-loops stick out on top
        width = right + _PAD
        height = bottom + (28 + 16 * n_back if n_back else 0) + _PAD
    width = max(width, 360.0)
    legend, legend_h = _legend(width)
    parts = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.0f}" height="{height + legend_h:.0f}" '
            f'viewBox="0 {-legend_h:.0f} {width:.0f} {height + legend_h:.0f}" preserveAspectRatio="xMidYMin meet" '
            'font-family="Roboto, sans-serif" font-size="12">'
        ),
        "<defs>",
        (
            f'<marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerUnits="userSpaceOnUse" markerWidth="9" markerHeight="9" '
            f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{_INK_2}"/></marker>'
        ),
        "</defs>",
        f'<rect x="0" y="{-legend_h:.0f}" width="{width:.0f}" height="{height + legend_h:.0f}" fill="{_SURFACE}"/>',
        *legend,
    ]

    back_i = 0
    for e in graph.edges:
        s, t = placed[e.source], placed[e.target]
        tip = escape(f"{e.source} → {e.target}: {e.count} use{'s' if e.count != 1 else ''} of {', '.join(sorted(e.artifacts))}")
        stroke = 1.2 + min(2.0, 0.5 * (e.count**0.5))
        if e.source == e.target:  # self-loop: on the node's right (vertical) or top
            if vertical:
                x, y0, y1 = s.x + s.w, s.y + _H * 0.3, s.y + _H * 0.7
                d = f"M{x:.1f},{y0:.1f} C{x + 38:.1f},{y0 - 14:.1f} {x + 38:.1f},{y1 + 14:.1f} {x:.1f},{y1:.1f}"
            else:
                x0, x1, y = s.x + s.w * 0.62, s.x + s.w * 0.38, s.y
                d = f"M{x0:.1f},{y:.1f} C{x0 + 20:.1f},{y - 38:.1f} {x1 - 20:.1f},{y - 38:.1f} {x1:.1f},{y:.1f}"
            parts.append(_edge(d, tip, stroke, dashed=True))
        elif (e.source, e.target) in feedback:
            back_i += 1
            if vertical:  # out right, up a lane right of everything, into the target's right
                lane = right + 40 + 16 * back_i
                sm, tm = s.y + _H * 0.6, t.y + _H * 0.4
                pts = [(s.x + s.w, sm), (lane, sm), (lane, tm), (t.x + t.w, tm)]
            else:  # out right, down a column gap, back along the bottom, up into the target
                yb, off = bottom + 14 + 16 * back_i, 10 + 7 * back_i
                sr, sm, tx = s.x + s.w, s.y + _H / 2, t.x + t.w * (0.35 + 0.1 * (back_i % 3))
                pts = [(sr, sm), (sr + off, sm), (sr + off, yb), (tx, yb), (tx, t.y + _H)]
            d = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts)
            parts.append(_edge(d, tip, stroke, dashed=True))
        elif vertical:
            x0, y0, x1, y1 = s.x + s.w / 2, s.y + _H, t.x + t.w / 2, t.y
            dy = max(20.0, (y1 - y0) / 2)
            d = f"M{x0:.1f},{y0:.1f} C{x0:.1f},{y0 + dy:.1f} {x1:.1f},{y1 - dy:.1f} {x1:.1f},{y1:.1f}"
            parts.append(_edge(d, tip, stroke))
        else:
            x0, y0, x1, y1 = s.x + s.w, s.y + _H / 2, t.x, t.y + _H / 2
            dx = max(30.0, (x1 - x0) / 2)
            d = f"M{x0:.1f},{y0:.1f} C{x0 + dx:.1f},{y0:.1f} {x1 - dx:.1f},{y1:.1f} {x1:.1f},{y1:.1f}"
            parts.append(_edge(d, tip, stroke))

    for name, p in placed.items():
        n = graph.nodes[name]
        colour = PHASES[phase(n.activity_type, n.external)][1]
        tip = escape(
            f"{name} ({n.activity_type})"
            + (f"\n{n.runs} runs: {n.current} current, {n.failed} failed, {n.runs - n.current - n.failed} superseded" if n.runs else "")
            + ("\nclick to list its runs" if n.runs else "")
            + (f"\nworkflows: {', '.join(sorted(n.workflows))}" if n.workflows else "")
            + ("\nproduces inputs for this workflow; runs elsewhere" if n.external else "")
        )
        ring = f'stroke="{_INK}" stroke-width="2.5"' if name == selected else f'stroke="{colour}" stroke-width="1.5"'
        dash = ' stroke-dasharray="4 3"' if n.external else ""
        parts += [
            f'<g data-stage="{escape(name)}" style="cursor:pointer"><title>{tip}</title>',
            f'<rect x="{p.x:.1f}" y="{p.y:.1f}" width="{p.w:.1f}" height="{_H}" rx="6" fill="#ffffff" {ring}{dash}/>',
            f'<rect x="{p.x:.1f}" y="{p.y:.1f}" width="6" height="{_H}" rx="3" fill="{colour}"/>',
            f'<text x="{p.x + 14:.1f}" y="{p.y + 19:.1f}" fill="{_INK}" font-weight="500" font-size="13">{escape(name)}</text>',
            f'<text x="{p.x + 14:.1f}" y="{p.y + 36:.1f}" fill="{_INK_2}" font-size="11">{escape(_subtitle(n))}</text>',
        ]
        if n.failed:
            parts.append(
                f'<text x="{p.x + p.w - 8:.1f}" y="{p.y + 36:.1f}" text-anchor="end" fill="{_FAILED}" font-size="11">⚠ {n.failed} failed</text>'
            )
        parts.append("</g>")
    parts.append("</svg>")
    return "\n".join(parts)


def _legend(width: float) -> tuple[list[str], float]:
    """Legend items (phases, then the loop-back line style), wrapped to `width`;
    drawn above y = 0. Returns (SVG parts, height)."""
    items = [(label, colour) for label, colour in PHASES.values()] + [("loop back", None)]
    rows: list[list[tuple[str, str | None, float]]] = [[]]
    x = _PAD
    for label, colour in items:
        w = 17 + 6.2 * len(label) + 22
        if rows[-1] and x + w > width - _PAD:
            rows.append([])
            x = _PAD
        rows[-1].append((label, colour, x))
        x += w
    height = 12 + 18 * len(rows)
    parts = []
    for i, row in enumerate(rows):
        y = -height + 10 + 18 * i
        for label, colour, x in row:
            if colour:
                parts.append(f'<rect x="{x:.0f}" y="{y:.0f}" width="12" height="12" rx="3" fill="{colour}"/>')
            else:
                parts.append(
                    f'<line x1="{x:.0f}" y1="{y + 6:.0f}" x2="{x + 13:.0f}" y2="{y + 6:.0f}" stroke="{_INK_2}" stroke-width="1.5" stroke-dasharray="4 3"/>'
                )
            parts.append(f'<text x="{x + 17:.0f}" y="{y + 10:.0f}" fill="{_INK_2}">{escape(label)}</text>')
    return parts, height


def _edge(d: str, tip: str, stroke: float, dashed: bool = False) -> str:
    dash = ' stroke-dasharray="6 4"' if dashed else ""
    # a wide transparent copy underneath is the hover target for the tooltip
    return (
        f'<g><title>{tip}</title><path d="{d}" fill="none" stroke="transparent" stroke-width="12"/>'
        f'<path d="{d}" fill="none" stroke="{_INK_2}" stroke-opacity="0.75" stroke-width="{stroke:.1f}" stroke-linejoin="round"{dash} '
        'marker-end="url(#arrow)"/></g>'
    )
