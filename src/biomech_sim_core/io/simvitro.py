"""Read simVITRO (Cleveland Clinic robotic joint testing) exports (ADR-0022).

An export has, per trial, `Data/*main_processed.tdms` (time-synchronised channels) and
for left knees `*_main_processed_Left.tdms` (the same in the physical left-knee
representation), and `Configuration/*.sVprj`, a zip of LabVIEW-style `.cfg` files
(`State.cfg`: states, probed points, sensor transforms). Open Knee(s) Generation 2
publishes them per specimen (https://simtk.org/projects/openknee).

Conventions (checked on oks003): `.cfg` positions are in metres, poses as
`x y z roll pitch yaw` in metres and radians, with roll, pitch, yaw rotations about the
fixed x, y, z axes (scipy `Rotation.from_euler("xyz", ...)`): the only order under which
the probed MRI-sphere points fit spheres. TDMS channels state their own unit
(`unit_string`; trial sensor positions are in mm).

Requires the `experiments` extra (nptdms, polars).
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from typing import Any

_ARRAY = re.compile(r"^<size\(s\)=([\d ]+)>\s*(.*)$", re.DOTALL)
_SECTION = re.compile(r"^\[(.+)\]\s*$")
_ENTRY = re.compile(r'^(.+?) = "(.*)"\s*$', re.DOTALL)


def parse_value(text: str) -> Any:
    """A `.cfg` value: `"<size(s)=n m> v v ..."` -> nested lists (floats, or strings if
    not numeric) of that shape; anything else stays a string."""
    m = _ARRAY.match(text)
    if not m:
        return text
    shape = [int(s) for s in m.group(1).split()]
    if 0 in shape:
        return []  # an empty array (e.g. no points collected)
    items = m.group(2).split()
    try:
        values: list[Any] = [float(v) for v in items]
    except ValueError:
        return text  # not a numeric array: keep it exactly
    n = 1
    for s in shape:
        n *= s
    if n != len(values):
        return text
    for s in reversed(shape[1:]):
        values = [values[i : i + s] for i in range(0, len(values), s)]
    return values


def parse_cfg(text: str) -> dict[str, dict[str, Any]]:
    """{section: {key: value}} of a simVITRO `.cfg` (INI-like, quoted values, values may
    span lines). Keys repeat across sections, not within one."""
    out: dict[str, dict[str, Any]] = {}
    section = out.setdefault("", {})
    pending: str | None = None
    for line in text.splitlines():
        if pending is not None:
            pending += "\n" + line
            if line.rstrip().endswith('"'):
                m = _ENTRY.match(pending)
                if m:
                    section[m.group(1)] = parse_value(m.group(2))
                pending = None
            continue
        if not line.strip():
            continue
        if s := _SECTION.match(line):
            section = out.setdefault(s.group(1), {})
            continue
        if m := _ENTRY.match(line):
            section[m.group(1)] = parse_value(m.group(2))
        elif ' = "' in line:
            pending = line  # a value continues on the next line(s)
    if not out[""]:
        del out[""]
    return out


def read_project(path: Path) -> dict[str, Any]:
    """{member file name: parsed .cfg (or the text of other members)} of an `.sVprj`."""
    out: dict[str, Any] = {}
    with zipfile.ZipFile(path) as z:
        for name in sorted(z.namelist()):
            text = z.read(name).decode("utf-8", errors="replace")
            out[name] = parse_cfg(text) if name.lower().endswith(".cfg") else text
    return out


def read_trial(path: Path) -> tuple[Any, dict[str, str], dict[str, Any]]:
    """(table, units, extras) of a processed trial `.tdms`.

    table: polars DataFrame with `time` (s, from the channels' sample interval) and one
    float64 column per time-series channel, named "<group>/<channel>". units: column ->
    unit ("" if the file gives none). extras: groups that are not time series (other
    lengths, e.g. the nominal JCS position) as lists, and the start time."""
    import numpy as np
    import polars as pl
    from nptdms import TdmsFile

    f = TdmsFile.read(path)
    lengths = [len(c) for g in f.groups() for c in g.channels()]
    n = max(set(lengths), key=lengths.count) if lengths else 0  # the time-series length
    columns: dict[str, Any] = {}
    units: dict[str, str] = {}
    extras: dict[str, Any] = {}
    dt = start = None
    for g in f.groups():
        for c in g.channels():
            key = f"{g.name}/{c.name}"
            data = c[:]
            if len(data) == n and np.issubdtype(np.asarray(data).dtype, np.number):
                columns[key] = np.asarray(data, dtype=np.float64)
                units[key] = str(c.properties.get("unit_string", ""))
                dt = dt or c.properties.get("wf_increment")
                start = start or c.properties.get("wf_start_time")
            else:
                extras[key] = np.asarray(data).tolist()
    if not columns:
        raise ValueError(f"{path}: no time-series channels")
    time = np.arange(n, dtype=np.float64) * float(dt or 0.0)
    table = pl.DataFrame({"time": time} | columns)
    units = {"time": "s"} | units
    if start is not None:
        extras["start_time"] = str(start)
    return table, units, extras


def trial_condition(name: str) -> tuple[str | None, float | None]:
    """(condition, nominal flexion in degrees) from a trial folder name, e.g.
    "014_AllLaxity 90deg" -> ("laxity", 90.0), "002_passive flexion_0-90" ->
    ("passive_flexion", None)."""
    low = name.lower()
    condition = (
        "laxity"
        if "laxity" in low
        else "combined_loads"
        if "combined" in low
        else "passive_flexion"
        if "passive flexion" in low
        else "preconditioning"
        if "precondition" in low
        else None
    )
    m = re.search(r"(\d+(?:\.\d+)?)\s*deg", low)
    return condition, float(m.group(1)) if m else None
