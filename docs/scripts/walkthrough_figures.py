"""Figures for the knee_contact walkthrough (docs/walkthrough/), from a study's results.

    uv run --group docs python docs/scripts/walkthrough_figures.py [workflows/knee_contact]

Reads the study's handles and blob store (a record run of all four workflows) and writes
PNGs to docs/walkthrough/_images/. Colours: the first three categorical slots of the
docs palette and a single-hue (blue) ramp for magnitudes.
"""

from __future__ import annotations

import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import polars as pl
from matplotlib.collections import PolyCollection

from biomech_sim_core.io.febio_result import FebioResult
from biomech_sim_core.storage import LocalBlobStore
from biomech_sim_core.workflow import ArtifactHandle

SERIES = ["#257de0", "#f47230", "#00b894"]  # categorical slots 1-3
TEXT, TEXT_2, GRID = "#191919", "#666666", "#e6e6e6"
OUT = Path(__file__).resolve().parents[1] / "walkthrough" / "_images"

plt.rcParams.update(
    {
        "font.size": 10,
        "text.color": TEXT,
        "axes.labelcolor": TEXT_2,
        "axes.edgecolor": GRID,
        "axes.titlesize": 11,
        "axes.titleweight": "bold",
        "axes.titlelocation": "left",
        "xtick.color": TEXT_2,
        "ytick.color": TEXT_2,
        "axes.grid": True,
        "grid.color": GRID,
        "grid.linewidth": 0.8,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "lines.linewidth": 2,
        "savefig.dpi": 200,
        "savefig.bbox": "tight",
        "figure.facecolor": "white",
    }
)


def handle(study: Path, rel: str) -> dict:
    return ArtifactHandle.read(study / "handles" / rel).artifacts


def table(store: LocalBlobStore, art) -> pl.DataFrame:
    return pl.read_parquet(store.local_path(art.digest))


def tibial_pressure(study: Path, store: LocalBlobStore) -> None:
    """Traction pressure on the tibial cartilage at the end of production, seen from above."""
    art = next(iter(handle(study, "knee001/hdf5.json").values()))
    with FebioResult(store.local_path(art.digest)) as r:
        last = r.n_states - 1
        x = r.displaced_points(last)
        surfaces = ["lateral_tibial_cartilage_articular_side", "medial_tibial_cartilage_articular_side"]
        polys, values = [], []
        for s in surfaces:
            p = r.traction_pressure(last, s)
            assert p is not None, s
            polys.append(x[r.surfaces[s].facets][:, :, :2])  # LPS: x left, y posterior
            values.append(p)
    polys_all, v = np.concatenate(polys), np.concatenate(values)
    fig, ax = plt.subplots(figsize=(6.4, 4.2))
    vmax = float(np.percentile(v[v > 0], 99.5))
    pc = PolyCollection(list(polys_all), array=np.where(v > 0, v, np.nan), cmap="Blues", edgecolors="none")
    pc.set_clim(0, vmax)
    pc.cmap.set_bad("#eeeeee")
    ax.add_collection(pc)
    ax.autoscale_view()
    ax.set_aspect("equal")
    ax.invert_yaxis()  # anterior up
    ax.invert_xaxis()  # seen from above: the patient's left (+x in LPS) on the viewer's left
    ax.grid(False)
    ax.set_xticks([])
    ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_visible(False)
    for s, poly in zip(surfaces, polys, strict=True):
        cx = poly.reshape(-1, 2)[:, 0].mean()
        ax.text(cx, poly[:, :, 1].max() + 2, s.split("_")[0], ha="center", va="top", color=TEXT_2)
    cb = fig.colorbar(pc, ax=ax, shrink=0.8, pad=0.02)
    cb.set_label("traction pressure (MPa)")
    cb.outline.set_visible(False)
    ax.set_title("Tibial cartilage contact pressure at 1000 N, seen from above")
    ax.text(0, -0.1, "Grey: not in contact. Anterior at the top. Production mesh (h0_7).", transform=ax.transAxes, color=TEXT_2, fontsize=8)
    fig.savefig(OUT / "tibial_pressure.png")
    plt.close(fig)


GROUPS = {
    "cartilage stress and strain": lambda m, r: "cartilage" in r and "traction" not in m,
    "meniscus stress and strain": lambda m, r: "meniscus" in r,
    "cartilage contact pressure": lambda m, r: "traction" in m,
}


def convergence(study: Path, store: LocalBlobStore) -> None:
    """Lowest gamma pass rate to the next finer level, by tissue group."""
    arts = handle(study, "mesh_convergence/knee001/mesh_convergence.json")
    df = table(store, arts["table"]).filter(pl.col("assessed") & pl.col("gamma_pass_to_finer").is_not_null())
    levels = arts["summary"].metadata.extra["levels"]
    order = [lv["level"] for lv in levels if lv["level"] != levels[-1]["level"]]
    fig, ax = plt.subplots(figsize=(6.4, 3.6))
    for (group, keep), color in zip(GROUPS.items(), SERIES, strict=True):
        rows = df.filter(pl.struct("metric", "region").map_elements(lambda s, k=keep: k(s["metric"], s["region"]), return_dtype=pl.Boolean))
        worst = [100 * float(rows.filter(pl.col("level") == lv)["gamma_pass_to_finer"].to_numpy().min()) for lv in order]
        ax.plot(order, worst, color=color, marker="o", markersize=7, markeredgecolor="white", markeredgewidth=1.5, label=group)
        ax.annotate(
            f"{worst[-1]:.1f}%", (len(order) - 1, worst[-1]), xytext=(8, 0), textcoords="offset points", va="center", color=TEXT_2, fontsize=8
        )
    ax.axhline(95, color=TEXT_2, linewidth=1, linestyle=(0, (4, 3)))
    ax.text(0, 95.6, "95% pass rate needed", color=TEXT_2, fontsize=8)
    ax.set_ylabel("lowest gamma pass rate (%)")
    ax.set_xlabel("level, compared with the next finer one")
    ax.set_ylim(65, 101)
    ax.set_xlim(-0.2, len(order) - 0.5)
    ax.legend(frameon=False, loc="lower right", fontsize=8)
    ax.set_title("Mesh convergence: worst field of each tissue group")
    fig.savefig(OUT / "convergence.png")
    plt.close(fig)


def flexion(study: Path, store: LocalBlobStore) -> None:
    """99th-percentile traction pressure on the tibial cartilage through the flex phase
    (time 2 -> 3 is 0 -> 90 deg), over the facets in contact."""
    art = next(iter(handle(study, "flexion/knee001/hdf5.json").values()))
    sides = {"medial": [], "lateral": []}
    with FebioResult(store.local_path(art.digest)) as r:
        states = [i for i, t in enumerate(r.times) if t >= 2.0 - 1e-9]
        angle = (np.asarray(r.times)[states] - 2.0) * 90.0
        for i in states:
            for side, values in sides.items():
                p = r.traction_pressure(i, f"{side}_tibial_cartilage_articular_side")
                assert p is not None
                values.append(float(np.percentile(p[p > 0], 99)) if np.any(p > 0) else 0.0)
    fig, ax = plt.subplots(figsize=(6.4, 3.6))
    for (side, values), color in zip(sides.items(), SERIES[:2], strict=True):
        ax.plot(angle, values, color=color, label=f"{side} tibial cartilage")
        ax.annotate(side, (angle[-1], values[-1]), xytext=(6, 0), textcoords="offset points", va="center", color=TEXT_2, fontsize=8)
    ax.set_xlabel("flexion (deg)")
    ax.set_ylabel("traction pressure, 99th pct. (MPa)")
    ax.set_xlim(0, 99)
    ax.set_ylim(bottom=0)
    ax.set_xticks([0, 30, 60, 90])
    ax.legend(frameon=False, loc="lower left", fontsize=8)
    ax.set_title("Tibial cartilage contact pressure through flexion, 200 N")
    ax.text(0, -0.25, "Over the facets in contact; production mesh (h0_7), smooth_aug off.", transform=ax.transAxes, color=TEXT_2, fontsize=8)
    fig.savefig(OUT / "flexion_pressure.png")
    plt.close(fig)


def main() -> None:
    study = Path(sys.argv[1] if len(sys.argv) > 1 else "workflows/knee_contact").resolve()
    store = LocalBlobStore(study / ".biomech_sim" / "blobs")
    OUT.mkdir(parents=True, exist_ok=True)
    tibial_pressure(study, store)
    convergence(study, store)
    flexion(study, store)
    print(f"wrote {sorted(p.name for p in OUT.glob('*.png'))} to {OUT}")


if __name__ == "__main__":
    main()
