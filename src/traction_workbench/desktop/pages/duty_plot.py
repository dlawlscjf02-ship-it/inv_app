"""Original solved points only. Drawing, point selection and CSV use the same immutable records."""

from __future__ import annotations

import json
import math

from ...i18n import tr
from .duty_view import category, shown, word
from . import duty_trace

SERIES = (
    ("duration", "지속시간 경계 · 모델", "Duration boundary · model"),
    ("duration_observed", "지속시간 경계 · 시험 관측", "Duration boundary · observations"),
    ("duration_physical", "지속시간 경계 · 실측 입증", "Duration boundary · measured evidence"),
    ("model", "속도·토크 격자의 모델 판정", "Model at sampled speeds and torques"),
    ("observed", "속도·토크 격자의 시험 관측", "Observations at sampled speeds and torques"),
    ("measured", "속도·토크 격자의 실측 입증", "Measured evidence at sampled speeds and torques"),
    ("change", "속도·토크 격자의 설계 변경 영향", "Gains and losses at sampled speeds and torques"),
)
COLORS = {
    "PASS": ("#227454", "o"),
    "FAIL": ("#ad4131", "X"),
    "UNKNOWN": ("#75716d", "s"),
    "gained": ("#227454", "P"),
    "lost": ("#ad4131", "X"),
    "common_pass": ("#197288", "o"),
    "common_fail": ("#985d25", "v"),
    "undetermined": ("#75716d", "s"),
}
ENV = ("dc_V", "coolant_C", "oil_C", "rest_s", "cycles", "initial")


def quantities(run, choice=None):
    result = (
        [(tr(ko, en), kind) for kind, ko, en in SERIES]
        if run["result"]["cells"] or run["result"]["queries"]
        else []
    )
    return result + duty_trace.options(run, choice or _default(run["result"]))


def selection(view):
    entry = view.entry()
    if not entry:
        return None
    i, row, design, _ = entry
    section = view.section.currentData()
    if section in ("decision", "repairs", "test_plan", "test_questions", "source_rows"):
        from .duty_selection import first_query

        ids = {first_query(row)} if section == "decision" else set(row.get("query_ids", []))
        points = view.run["result"]["queries"]
        for j, question in enumerate(points):
            if question["id"] in ids and any(p["design_id"] == design for p in question["results"]):
                return ("queries", j, design)
        return ("none", 0, design)
    return (section, i, design)


def _default(result):
    for s in ("queries", "cells"):
        if result[s]:
            return s, 0, result["baseline_id"]
    return None


def _axis(run, choice):
    res = run["result"]
    choice = choice or _default(res)
    if not choice:
        return None
    s, i, design = choice
    if s not in res:
        return None
    row = res[s][i]
    if s in ("cells", "queries", "next_tests"):
        return row["condition"], design
    if s == "boundaries":
        c = next((v["condition"] for v in res["cells"] if v["profile_id"] == row["profile_id"]), None)
        return (c, design) if c else None
    return None


def _same(a, b, keys):
    return all(a.get(k) == b.get(k) for k in keys)


def context(run, key, choice):
    active = _axis(run, choice)
    if not active:
        return tr("표에서 운전점을 선택하세요.", "Select a duty in the table.")
    c, design = active
    load = (
        f"{shown(c.get('speed_rpm'))} rpm · {shown(c.get('torque_Nm'))} N·m"
        if key.startswith("duration")
        else f"{shown(c.get('load_s'))} s · {design}"
    )
    return (
        load
        + f" · {shown(c.get('dc_V'))} V · "
        + tr("냉각수/기어유", "Coolant/gear oil")
        + f" {shown(c.get('coolant_C'))}/{shown(c.get('oil_C'))} °C · "
        + tr("휴지", "Rest")
        + f" {shown(c.get('rest_s'))} s · ×{shown(c.get('cycles'))}  |  "
        + tr("표본 사이의 조건은 추가 검증이 필요합니다.", "Intervening conditions require further evidence.")
    )


def _point(tag, index, row, r, sampled, status, x, y):
    c = row["condition"]
    e = r.get("evidence", {})
    return {
        "x": x,
        "y": y,
        "mark": status,
        "source_group": tag,
        "source_index": index,
        "condition_id": row.get("profile_id", row.get("id", "")),
        "design_id": r["design_id"],
        "design_key": r["design_key"],
        "speed_rpm": c.get("speed_rpm"),
        "torque_Nm": c.get("torque_Nm"),
        "load_s": c.get("load_s"),
        "dc_V": c.get("dc_V"),
        "coolant_C": c.get("coolant_C"),
        "oil_C": c.get("oil_C"),
        "rest_s": c.get("rest_s"),
        "cycles": c.get("cycles"),
        "initial": json.dumps(c.get("initial"), ensure_ascii=False),
        "model_status": r["status"],
        "limiter": r.get("limiter"),
        "origin": r.get("origin"),
        "observed_status": e.get("observed_status"),
        "measured_status": e.get("status"),
        "matched_ids": ",".join(e.get("matched_ids", [])),
        "comparison": category(row, r["design_id"]),
        "source_type": sampled,
    }


def points(run, key, choice=None):
    res = run["result"]
    active = _axis(run, choice)
    if not active:
        return []
    ref, design_id = active
    ids = [d["id"] for d in res["designs"]]
    points = []
    duration = key.startswith("duration")
    evidence_key = {
        "observed": "observed_status",
        "duration_observed": "observed_status",
        "measured": "status",
        "duration_physical": "status",
    }.get(key)
    actual_keys = set()
    for tag in ("queries", "cells"):
        for i, row in enumerate(res[tag]):
            c = row["condition"]
            if not _same(c, ref, ENV):
                continue
            if duration:
                if not _same(c, ref, ("speed_rpm", "torque_Nm")):
                    continue
            elif c.get("load_s") != ref.get("load_s"):
                continue
            for r in row["results"]:
                if not duration and r["design_id"] != design_id:
                    continue
                status = r["status"]
                if evidence_key:
                    status = r.get("evidence", {}).get(evidence_key, "UNKNOWN")
                if key == "change":
                    status = category(row, r["design_id"])
                if status not in COLORS:
                    continue
                x, y = (
                    (c.get("load_s"), ids.index(r["design_id"]))
                    if duration
                    else (c.get("speed_rpm"), c.get("torque_Nm"))
                )
                if not all(isinstance(n, (int, float)) and math.isfinite(n) for n in (x, y)):
                    continue
                points.append(
                    _point(
                        tag, i, row, r, "customer_query" if tag == "queries" else "display_sample", status, x, y
                    )
                )
                actual_keys.add((r["design_id"], c.get("load_s")))
    if duration:
        profiles = {
            cell["profile_id"]: cell
            for cell in res["cells"]
            if _same(cell["condition"], ref, (*ENV, "speed_rpm", "torque_Nm"))
        }
        for i, b in enumerate(res["boundaries"]):
            source = profiles.get(b["profile_id"])
            if source is None:
                continue
            design = b["design_id"]
            r = next(row for row in source["results"] if row["design_id"] == design)
            for sample in b.get("samples", []):
                t = sample["load_s"]
                if (design, t) in actual_keys:
                    continue
                e = {
                    "status": sample.get("physical_status", "UNKNOWN"),
                    "observed_status": sample.get("observed_status", "UNKNOWN"),
                    "matched_ids": sample.get("matched_ids", []),
                }
                data = _point(
                    "boundaries",
                    i,
                    {**source, "condition": {**source["condition"], "load_s": t}},
                    {**r, "status": sample["status"], "limiter": sample.get("limiter"), "evidence": e},
                    "boundary_sample",
                    e[evidence_key] if evidence_key else sample["status"],
                    t,
                    ids.index(design),
                )
                data["comparison"] = None
                points.append(data)
                actual_keys.add((design, t))
    return points


def draw(ax, run, key, choice=None):
    if key.startswith("trace/"):
        return duty_trace.draw(ax, run, key)
    pts = points(run, key, choice)
    res = run["result"]
    if not pts:
        ax.text(
            0.5,
            0.5,
            tr("비교 설계 또는 계산한 운전점을 선택하세요.", "Select a comparison design or an evaluated duty."),
            ha="center",
            va="center",
            transform=ax.transAxes,
        )
        ax.set_axis_off()
        return
    for status, (color, marker) in COLORS.items():
        group = [p for p in pts if p["mark"] == status]
        if group:
            ax.scatter(
                [p["x"] for p in group],
                [p["y"] for p in group],
                s=46,
                c=color,
                marker=marker,
                label=word(status),
                zorder=3,
            )
    if key.startswith("duration"):
        ax.set_xlabel(tr("부하 지속시간 (s)", "Loaded duration (s)"))
        ax.set_yticks(
            range(len(res["designs"])),
            [d["id"] if len(d["id"]) <= 24 else d["id"][:22] + "…" for d in res["designs"]],
        )
        ax.set_ylim(-0.5, len(res["designs"]) - 0.5)
    else:
        ax.set_xlabel(tr("감속기 출력축 속도 (rpm)", "Reducer output speed (rpm)"))
        ax.set_ylabel(tr("감속기 출력축 토크 (N·m)", "Reducer output torque (N·m)"))
    ax.legend(fontsize="x-small", ncols=3)
    ax.grid(alpha=0.18)


def hit(run, key, x, y, choice=None):
    pts = points(run, key, choice)
    if not pts or not all(isinstance(n, (int, float)) and math.isfinite(n) for n in (x, y)):
        return None
    xs = [p["x"] for p in pts]
    ys = [p["y"] for p in pts]
    # A click between two evaluated points never invents an interpolated value.
    sx = max(max(xs) - min(xs), max(map(abs, xs)) * 0.10, 1)
    sy = max(max(ys) - min(ys), max(map(abs, ys)) * 0.10, 1)

    def distance(p):
        return ((x - p["x"]) / sx) ** 2 + ((y - p["y"]) / sy) ** 2

    closest = min(pts, key=distance)
    return closest if distance(closest) <= 0.045**2 else None


def inspect(point):
    if not point:
        return tr(
            "계산한 표본을 선택하세요. 점 사이의 운전능력은 추가 검증이 필요합니다.",
            "Select an evaluated sample. Intervening conditions require more evidence.",
        )
    p = point
    return (
        f"{p['condition_id']} · {p['design_id']} · {shown(p['speed_rpm'])} rpm · {shown(p['torque_Nm'])} N·m · "
        f"{shown(p['load_s'])} s · {word(p['model_status'])} ({p['limiter']}) · "
        + tr("실측", "Measured")
        + " "
        + shown(word(p["measured_status"]))
    )


def columns(run, key, choice=None):
    if key.startswith("trace/"):
        return duty_trace.columns(run, key)
    pts = points(run, key, choice)
    fields = (
        "source_type",
        "source_group",
        "source_index",
        "condition_id",
        "design_id",
        "design_key",
        "speed_rpm",
        "torque_Nm",
        "load_s",
        "dc_V",
        "coolant_C",
        "oil_C",
        "rest_s",
        "cycles",
        "initial",
        "model_status",
        "limiter",
        "origin",
        "observed_status",
        "measured_status",
        "matched_ids",
        "comparison",
    )
    return {"run_id": [run["id"]] * len(pts), **{k: [p[k] for p in pts] for k in fields}}
