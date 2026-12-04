"""Mesh-convergence panel (ADR-0012, ADR-0014): the verdict, the levels and the QoI
table of a `mesh_convergence` activity; clicking a QoI opens the production level's
result in the 3-D panel, showing that QoI's field, region, time and baseline. An rms
QoI's map button shows where it differs from the next finer level, on the finest mesh.

`load_convergence` reads the activity's two outputs (summary JSON, long Parquet table)
into a `Convergence`; the UI is built by `ConvergencePanel`.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from trame.widgets import html
from trame.widgets import vuetify3 as v3

from ..models import Artifact, FileFormat
from ..storage.local import LocalBlobStore
from .widgets import hinted

#: Status colours (dataviz reference palette, fixed); always shown with icon + label.
STATUS = {
    "converged": ("#0ca30c", "mdi-check-circle", "converged"),
    "not_converged": ("#d03b3b", "mdi-close-circle", "not converged"),
    "not_assessed": ("#fab219", "mdi-alert", "not assessed"),
}


@dataclass
class Convergence:
    summary: dict[str, Any]
    rows: list[dict[str, Any]]  # one per (metric, region, time point), see `qoi_rows`
    levels: list[str]  # coarse to fine
    subject: str | None
    differences: Artifact | None = None  # the difference maps (VTKHDF), if written

    @property
    def finer_level(self) -> str | None:
        """The level the production level is judged against."""
        production = self.summary.get("production_level")
        i = self.levels.index(production) + 1 if production in self.levels else len(self.levels)
        return self.levels[i] if i < len(self.levels) else None


def is_convergence(artifact: Artifact, sibling_names: set[str]) -> bool:
    """A mesh_convergence output: its activity also made the summary and the table."""
    return artifact.format in (FileFormat.JSON, FileFormat.PARQUET) and {"mesh_convergence", "mesh_convergence_summary"} <= sibling_names


def load_convergence(outputs: list[Artifact], store: LocalBlobStore) -> Convergence:
    """From the outputs of one mesh_convergence activity."""
    import polars as pl

    summary_art = next(a for a in outputs if a.name == "mesh_convergence_summary")
    table_art = next(a for a in outputs if a.name == "mesh_convergence")
    summary = json.loads(store.local_path(summary_art.digest).read_text())
    df = pl.read_parquet(store.local_path(table_art.digest))
    levels = [r["level"] for r in sorted(summary["levels"], key=lambda r: r["level_index"])]
    subject = df["subject"][0] if "subject" in df.columns and len(df) else None
    differences = next((a for a in outputs if a.name == "mesh_convergence_differences" and store.exists(a.digest)), None)
    return Convergence(summary, qoi_rows(df, levels, summary.get("production_level")), levels, subject, differences)


def _tolerance(value: float | None) -> str:
    """e.g. 5%, 7.5%; "" for tables written before the column existed."""
    return "" if value is None else f"{100 * value:g}%"


def qoi_rows(df: Any, levels: list[str], production: str | None) -> list[dict[str, Any]]:
    """One row per (metric, region, time point): values per level, the production
    level's relative change to the next finer level, and whether it is assessed."""
    tolerance_rows = []
    keys = ("metric", "region", "time_point")
    for group in df.partition_by(list(keys), maintain_order=True):
        first = group.row(0, named=True)
        by_level = {r["level"]: r for r in group.iter_rows(named=True)}
        prod = by_level.get(production or "", {})
        change = prod.get("rel_change_to_finer")
        assessed = bool(first["assessed"])
        ok = prod.get("within_tolerance")
        status = "info" if not assessed else ("pass" if ok else "fail" if ok is False else "n/a")
        tolerance_rows.append(
            {
                "id": len(tolerance_rows),
                "metric": first["metric"],
                "region": first["region"],
                "time_point": first["time_point"],
                "time": first["time"],
                "baseline_time": first.get("baseline_time"),
                "variable": first["variable"],
                "measure": first["measure"],
                "location": first.get("location") or "element",
                "unit": first["unit"],
                "threshold": first.get("threshold"),
                "values": [_fmt(by_level.get(lv, {}).get("value")) for lv in levels],
                "change": change,
                "change_label": "" if change is None or (isinstance(change, float) and math.isnan(change)) else f"{100 * change:.1f}%",
                "tolerance_label": _tolerance(first.get("tolerance")) if assessed else "",
                "gamma_label": _percent(prod.get("gamma_pass_to_finer")),
                "status": status,
                "assessed": assessed,
            }
        )
    return sort_rows(tolerance_rows, "region")


_STATUS_ORDER = {"fail": 0, "pass": 1, "n/a": 2, "info": 3}


def _tail_rank(metric: str) -> tuple[int, float]:
    """The pointwise RMS change first, then the peak, then the more extreme tail: max,
    p99, p95 / min, p1, p5."""
    if metric.startswith("rms_"):
        return (-1, 0.0)
    m = re.match(r"(max|min)(?:_p([\d.]+))?_", metric)
    if not m or m[2] is None:
        return (0, 0.0)
    q = float(m[2])
    return (1, -q if m[1] == "max" else q)


def sort_rows(rows: list[dict[str, Any]], by: str) -> list[dict[str, Any]]:
    """ "region": grouped by region, then variable and measure, rms first, then the
    tails in order (peak, p1, p5 or peak, p99, p95), so one region's QoIs sit side by side.
    "change": failing first, largest change first (which mixes regions)."""
    if by == "change":
        return sorted(rows, key=lambda r: (_STATUS_ORDER[r["status"]], -(r["change"] or 0.0)))
    return sorted(rows, key=lambda r: (r["region"], r["variable"], r["measure"], _tail_rank(r["metric"])))


def _percent(v: Any) -> str:
    return "" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{100 * v:.1f}%"


def _fmt(v: Any) -> str:
    return "" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v:.4g}"


class ConvergencePanel:
    """Verdict, levels and QoIs; `on_open(row)` is called when a QoI is clicked,
    `on_difference(row)` when its difference-map button is."""

    def __init__(
        self, server: Any, on_open: Callable[[dict[str, Any]], None], on_difference: Callable[[dict[str, Any]], None], prefix: str = "cv_"
    ) -> None:
        self.state, self.p, self.on_open, self.on_difference = server.state, prefix, on_open, on_difference
        server.trigger(self.k("difference"))(self.open_difference)
        self.data: Convergence | None = None
        self._set(
            loaded=False,
            verdict={},
            levels=[],
            level_names=[],
            rows=[],
            has_maps=False,
            failing_only=False,
            assessed_only=True,
            n_rows=0,
            sort="region",
        )
        self.state.change(self.k("failing_only"), self.k("assessed_only"), self.k("sort"))(lambda **_: self._filter())

    def k(self, name: str) -> str:
        return self.p + name

    def _set(self, **values: Any) -> None:
        self.state.update({self.k(n): v for n, v in values.items()})

    def load(self, data: Convergence | None) -> None:
        self.data = data
        if data is None:
            self._set(loaded=False, rows=[], levels=[])
            return
        s = data.summary
        colour, icon, label = STATUS.get(s.get("verdict", ""), STATUS["not_assessed"])
        production = s.get("production_level")
        self._set(
            loaded=True,
            verdict={
                "colour": colour,
                "icon": icon,
                "label": label,
                "reason": s.get("reason") or "",
                "production": production,
                "tolerance": _tolerance(s.get("tolerance", 0)) + (" (some QoIs have their own)" if s.get("metric_tolerances") else ""),
                "subject": data.subject or "",
            },
            levels=[
                {
                    "level": r["level"] + (" (production)" if r["level"] == production else ""),
                    "elements": f"{r['n_elements']:,}",
                    "change": "" if r.get("max_rel_change_to_finer") is None else f"{100 * r['max_rel_change_to_finer']:.1f}%",
                    "ok": {True: "✓", False: "✗"}.get(r.get("within_tolerance"), "–"),
                    "worst": "" if not r.get("worst") else f"{r['worst']['metric']} · {r['worst']['region']}",
                }
                for r in sorted(s["levels"], key=lambda r: r["level_index"])
            ],
            level_names=data.levels,
            has_maps=data.differences is not None and data.finer_level is not None,
        )
        self._filter()

    def _filter(self) -> None:
        if self.data is None:
            return
        rows = self.data.rows
        if self.state[self.k("assessed_only")]:
            rows = [r for r in rows if r["assessed"]]
        if self.state[self.k("failing_only")]:
            rows = [r for r in rows if r["status"] == "fail"]
        self._set(rows=sort_rows(rows, self.state[self.k("sort")] or "region"), n_rows=len(rows))

    def open(self, row_id: int) -> None:
        if self.data is not None:
            self.on_open(self._row(row_id))

    def open_difference(self, row_id: int) -> None:
        if self.data is not None:
            self.on_difference(self._row(row_id))

    def _row(self, row_id: int) -> dict[str, Any]:
        assert self.data is not None
        return next(r for r in self.data.rows if r["id"] == row_id)

    def summary(self) -> None:
        """Verdict and levels (for a side column)."""
        k = self.k
        with html.Div(v_if=k("loaded")):
            with html.Div(classes="d-flex align-center mb-2"):
                v3.VIcon(f"{{{{ {k('verdict')}.icon }}}}", color=(f"{k('verdict')}.colour",), classes="mr-2")
                html.Span(f"{{{{ {k('verdict')}.label }}}}", classes="text-subtitle-1 font-weight-medium")
            html.Div(
                f"production level {{{{ {k('verdict')}.production }}}} · tolerance {{{{ {k('verdict')}.tolerance }}}} · "
                f"{{{{ {k('verdict')}.subject }}}}",
                classes="text-caption",
            )
            html.Div(f"{{{{ {k('verdict')}.reason }}}}", classes="text-caption mb-3")
            with v3.VTable(density="compact"):
                with html.Thead(), html.Tr():
                    for h in ("level", "elements", "max change", ""):
                        html.Th(h)
                with html.Tbody(), html.Tr(v_for=f"lv in {k('levels')}", key="lv.level"):
                    html.Td("{{ lv.level }}")
                    html.Td("{{ lv.elements }}")
                    html.Td("{{ lv.change }}")
                    html.Td("{{ lv.ok }}")
            html.Div(
                "Click a QoI to see its field on the production mesh: the QoI's time, baseline and region.",
                classes="text-caption text-medium-emphasis mt-3",
            )
            html.Div(
                "The map button of an rms QoI shows where the production level differs from the next finer one, on the finest mesh.",
                v_if=k("has_maps"),
                classes="text-caption text-medium-emphasis mt-1",
            )

    def table(self) -> None:
        """The QoI table (for the main area)."""
        k = self.k
        with hinted(classes="pa-3", v_if=k("loaded")):
            with html.Div(classes="d-flex align-center"):
                html.Span(f"{{{{ {k('n_rows')} }}}} QoIs", classes="text-subtitle-1 mr-6")
                v3.VSwitch(label="Failing only", v_model=(k("failing_only"),), density="compact", hide_details=True, classes="mr-6")
                v3.VSwitch(label="Assessed only", v_model=(k("assessed_only"),), density="compact", hide_details=True, classes="mr-6")
                with v3.VBtnToggle(v_model=(k("sort"),), density="compact", variant="outlined", mandatory=True, divided=True):
                    v3.VBtn("By region", value="region", size="small")
                    v3.VBtn("By change", value="change", size="small")
            with v3.VTable(density="compact", hover=True):
                with html.Thead(), html.Tr():
                    html.Th("")
                    html.Th("", v_if=k("has_maps"))
                    for h in ("QoI", "region", "t"):
                        html.Th(h)
                    html.Th("{{ name }}", v_for=f"name in {k('level_names')}", key="name", classes="text-right")
                    html.Th("change at production", classes="text-right")
                    html.Th("limit", classes="text-right", title="The QoI's tolerance: the study's, or its own")
                    html.Th("gamma pass", classes="text-right", title="Volume fraction within the value tolerance or a small shift (gamma <= 1)")
                with html.Tbody(), html.Tr(v_for=f"r in {k('rows')}", key="r.id", click=(self.open, "[r.id]"), style="cursor: pointer"):
                    with html.Td():
                        v3.VIcon("mdi-close-circle", v_if="r.status == 'fail'", color="#d03b3b", size="small")
                        v3.VIcon("mdi-check-circle", v_if="r.status == 'pass'", color="#0ca30c", size="small")
                        v3.VIcon("mdi-information-outline", v_if="r.status == 'info'", size="small", title="reported, not assessed")
                    with html.Td(v_if=k("has_maps")):
                        v3.VBtn(
                            icon="mdi-map-search-outline",
                            v_if="r.metric.startsWith('rms_')",
                            size="x-small",
                            variant="text",
                            title="Where it differs from the next finer level",
                            raw_attrs=[f"@click.stop=\"trigger('{k('difference')}', [r.id])\""],  # not the row's click
                        )
                    html.Td("{{ r.metric }}", classes="text-no-wrap")
                    html.Td("{{ r.region }}")
                    html.Td("{{ r.time_point }}")
                    html.Td("{{ v }}", v_for="(v, i) in r.values", key="i", classes="text-right")
                    html.Td("{{ r.change_label }}{{ r.status == 'fail' ? ' ✗' : '' }}", classes="text-right text-no-wrap")
                    html.Td("{{ r.tolerance_label }}", classes="text-right")
                    html.Td("{{ r.gamma_label }}", classes="text-right")
