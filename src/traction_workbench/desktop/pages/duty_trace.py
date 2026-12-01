"""Read a registered original acquisition for the selected product and duty, with its source ID on every export."""

from __future__ import annotations

import csv
from functools import lru_cache
import io

import numpy as np

from ...i18n import tr
from ...studies.duty_evidence import COLUMNS
from .duty_view import word

GROUPS = {
    "torque": ("출력축 토크", "Output torque", "N·m", ("output_torque_Nm",)),
    "temperature": ("온도", "Temperatures", "°C", ("winding_C", "junction_C", "coolant_C", "oil_C")),
    "voltage": ("DC 단자전압", "DC terminal voltage", "V", ("dc_V",)),
    "speed": ("출력축 속도", "Output speed", "rpm", ("output_speed_rpm",)),
}
NAMES = {
    "output_torque_Nm": ("출력축 토크", "Output torque"),
    "output_speed_rpm": ("출력축 속도", "Output speed"),
    "winding_C": ("권선", "Winding"),
    "junction_C": ("접합", "Junction"),
    "coolant_C": ("냉각수", "Coolant"),
    "oil_C": ("기어유", "Gear oil"),
    "dc_V": ("DC 단자", "DC terminal"),
}


def options(run, selection):
    if not selection or selection[0] not in ("queries", "cells"):
        return []
    group, index, design = selection
    result = next(r for r in run["result"][group][index]["results"] if r["design_id"] == design)
    ids = set(result.get("evidence", {}).get("matched_ids", []))
    captures = run["task"]["input"].get("evidence", {}).get("captures", [])
    return [
        (f"{c['id']} · {word(c['origin'])} · {tr(ko, en)}", f"trace/{i}/{key}")
        for i, c in enumerate(captures)
        if c["id"] in ids
        for key, (ko, en, _, _) in GROUPS.items()
    ]


@lru_cache(maxsize=2)
def _samples(raw):
    # The study validates the COLUMNS, finite values and monotonically increasing times when it binds this record.
    reader = csv.reader(io.StringIO(raw.lstrip("\ufeff")))
    if tuple(next(reader)) != tuple(COLUMNS):
        raise ValueError(
            tr("원본 CSV 열과 등록 포트를 확인하세요.", "Check the original CSV headers and registered ports.")
        )
    values = np.asarray([list(map(float, row)) for row in reader if row], dtype=float)
    values.setflags(write=False)
    return {name: values[:, i] for i, name in enumerate(COLUMNS)}


def capture(run, key):
    _, i, kind = key.split("/")
    c = run["task"]["input"]["evidence"]["captures"][int(i)]
    return c, GROUPS[kind], _samples(c["samples_csv"])


def note(run, key):
    c, _, _ = capture(run, key)
    return f"{word(c['origin'])} · {c['id']} · {c['acquisition_id']} · {c['source']} · {c['port']}"


def draw(ax, run, key):
    c, (ko, en, unit, channels), data = capture(run, key)
    for channel in channels:
        ax.plot(data["t_s"], data[channel], linestyle="none", marker=".", markersize=3, label=tr(*NAMES[channel]))
    ax.set_title(f"{c['id']} · {word(c['origin'])}", fontsize=10)
    ax.set_xlabel(tr("취득 시각 (s)", "Acquisition time (s)"))
    ax.set_ylabel(tr(ko, en) + f" ({unit})")
    ax.legend(fontsize="x-small", ncols=2)
    ax.grid(alpha=0.18)


def inspect(run, key, x, y):
    c, (_, _, unit, channels), data = capture(run, key)
    times = data["t_s"]
    if not np.isfinite([x, y]).all() or not times[0] <= x <= times[-1]:
        return tr("취득 표본 구간 밖", "Outside the acquisition")
    i = int(np.argmin(abs(times - x)))
    channel = min(channels, key=lambda k: abs(data[k][i] - y))
    return f"{c['id']} · {word(c['origin'])} · {times[i]:.8g} s · {tr(*NAMES[channel])} {data[channel][i]:.8g} {unit}"


def columns(run, key):
    c, _, data = capture(run, key)
    count = len(data["t_s"])
    return {
        **{
            k: [v] * count
            for k, v in (
                ("run_id", run["id"]),
                ("capture_id", c["id"]),
                ("acquisition_id", c["acquisition_id"]),
                ("origin", c["origin"]),
                ("design_key", c["design_key"]),
                ("raw_sha256", c.get("raw_sha256")),
            )
        },
        **data,
    }
