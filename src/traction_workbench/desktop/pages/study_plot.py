"""Linked views of the immutable run. A click reads the same row that was drawn."""

from __future__ import annotations

import bisect
import math

import numpy as np

from ...extensions.faultsim.safety import quantity_signal
from ...extensions.faultsim.labels import reaction_label
from ...i18n import tr
from ...plots import style
from . import decision_plot
from . import duty_plot

METRICS = {
    "system_loss_W": ("팩에서 축까지 손실", "Pack-to-shaft loss", "W"),
    "source_loss_W": ("전원 저항 손실", "Source loss", "W"),
    "drive_loss_W": ("구동계 손실", "Drive loss", "W"),
    "copper_loss_W": ("3상 동손", "Three-phase copper loss", "W"),
    "inverter_loss_W": ("인버터 손실", "Inverter loss", "W"),
    "current_margin_A": ("상전류 여유", "Peak phase current margin", "A"),
    "current_rating_A": ("인버터 상전류 정격", "Peak phase current rating", "A"),
    "current_peak_A": ("상전류 피크", "Peak phase current", "A"),
    "voltage_margin_V": ("상전압 여유", "Voltage margin", "V"),
    "terminal_voltage_V": ("인버터 DC 단자전압", "Inverter terminal voltage", "V"),
    "dc_current_A": ("평균 DC 전류", "Average DC current", "A"),
    "winding_temp_C": ("평형 권선 온도", "Winding equilibrium temperature", "°C"),
    "winding_margin_K": ("권선 온도 여유", "Winding temperature margin", "K"),
    "cost": ("선언 비용", "Declared cost", ""),
}
TRACE = {
    "v_dc": ("DC 링크 전압", "DC-link voltage", "V"),
    "T_shaft": ("축 토크", "Shaft torque", "N·m"),
    "i_a": ("a상 전류", "Phase a current", "A"),
    "bridge_actual": ("브리지 작동 상태", "Actual bridge state", ""),
}
COMPANION = {"v_dc": ("v_dc_meas", "측정", "Measured"), "T_shaft": ("T_request", "요구", "Request"),
             "i_a": ("i_a_meas", "측정", "Measured"), "bridge_actual": ("bridge", "명령", "Command")}
EVENTS = {"fault": ("고장 주입", "Fault", "#cf222e"), "detection": ("검출", "Detection", "#ab6900"),
          "actuation": ("작동", "Actuation", "#0969da"), "bridge": ("브리지 지령", "Bridge command", "#8957a1"),
          "plant": ("플랜트", "Plant", "#398886")}
DISP = {"PASS": ("충족", "Pass"), "FAIL": ("위반", "Fail"), "UNKNOWN": ("미결정", "Unknown"),
        "NOT_APPLICABLE": ("해당 없음", "N/A")}
QUANTITY = {"i_phase_abs": ("상전류 최대 절댓값", "Maximum absolute phase current", "A"),
            "i_bat_charge": ("충전 방향 전류", "Current, positive charge", "A"),
            "torque_brake": ("회전 반대 방향 토크", "Torque opposing rotation", "N·m"),
            "torque_abs": ("축 토크 절댓값", "Absolute shaft torque", "N·m"),
            "torque": TRACE["T_shaft"], "v_dc": TRACE["v_dc"], "bridge_in": TRACE["bridge_actual"],
            "speed": ("기계 속도", "Mechanical speed", "rpm"), "i_d": ("d축 전류", "d-axis current", "A")}
BRIDGE = {-1: "mixed", 0: "PWM", 1: "ASC-low", 2: "ASC-high", 3: "6SO", 4: "off",
          5: "sequence low", 6: "sequence high"}
PAGE_SIZE = 10


def _status(value):
    return tr(*DISP[value]) if value in DISP else str(value)


def _axis_label(item):
    ko, en, unit = item
    return tr(ko, en) + (f" [{unit}]" if unit else "")


def _valid(value):
    return isinstance(value, (float, int, np.number)) and math.isfinite(value)


def _fmt(value):
    return f"{value:.7g}" if _valid(value) else tr("미관측", "unobserved")


def quantities(run, duty_selection=None):
    kind, r = run["kind"], run["result"]
    if kind == "duty_envelope":
        return duty_plot.quantities(run, duty_selection)
    if kind == "bus_energy":
        return decision_plot.quantities(run)
    if kind == "experiment":
        choices = []
        n = len(r["candidates"])
        for metric in r["objectives"]:
            for start in range(0, n, PAGE_SIZE):
                page = f" · {start + 1}–{min(start + PAGE_SIZE, n)} / {n}" if n > PAGE_SIZE else ""
                choices.append((_axis_label(METRICS[metric]) + page, f"{metric}/{start}"))
        return choices
    if kind == "requirement":
        return [(tr("전류 운전점", "Current witness"), "dq"), (tr("토크와 속도", "Shaft torque and speed"), "torque")]
    if kind == "correlation":
        return [(tr("보정 전후 전압 잔차", "Voltage residual before and after fit"), "residual"),
                (tr("관측 단자전압", "Observed terminal voltage"), "observed")]
    if kind == "protection":
        choices = decision_plot.quantities(run) + [(_axis_label(label), k) for k, label in TRACE.items() if k in r.get("trace", {})]
        alternatives = (r.get("comparison") or {}).get("rows", [])
        for channel in ("v_dc", "T_shaft", "i_a"):
            if alternatives and all(channel in row["trace"] for row in alternatives):
                choices.append((tr("보호 전략 비교", "Strategy comparison") + " · " +
                                _axis_label(TRACE[channel]), "compare/" + channel))
        for req in r.get("evaluation", {}).get("tsr", []):
            title, key = req["id"] + " · " + _status(req["verdict"]), "tsr/" + req["id"]
            conditions = req["criterion"].get("conditions", [])
            if conditions:
                choices.extend((title + " · " + _axis_label(QUANTITY[c["quantity"]]), f"{key}/{j}")
                               for j, c in enumerate(conditions))
            else:
                choices.append((title, key))
        return choices
    return []


def _nearest(rows, x, y):
    """Closest plotted point in normalised axis units (amperes and volts may differ widely)."""
    if not rows:
        return None
    xs, ys = zip(*[(a, b) for a, b, _ in rows])
    sx, sy = max(xs) - min(xs) or 1.0, max(ys) - min(ys) or 1.0
    return min(rows, key=lambda p: ((x - p[0]) / sx)**2 + ((y - p[1]) / sy)**2)[2]


def _witnesses(r, key):
    rows = []
    for c in r.get("conditions", []):
        a, b = ((c["id_peak_A"], c["iq_peak_A"]) if key == "dq" else
                (c["scenario"]["speed_rpm_mechanical"], c["shaft_torque_Nm"]))
        if _valid(a) and _valid(b):
            rows.append((a, b, c))
    return rows


def _req_plot(ax, r, key):
    coords = _witnesses(r, key)
    for status in sorted({c["verdict"] for _, _, c in coords}):
        selected = [(a, b) for a, b, c in coords if c["verdict"] == status]
        ax.scatter(*zip(*selected), c=style.VERDICT.get(status, style.ACCENT), label=_status(status))
    if key == "dq":
        ax.set(xlabel="id [A · peak]", ylabel="iq [A · peak]", aspect="equal")
        angle = np.linspace(0., 2 * np.pi, 241)
        circles, boxes = set(), set()
        for _, _, c in coords:
            limits = {v["name"]: v["limit"] for v in c["constraints"]}
            current = limits.get("CURRENT")
            if _valid(current) and current not in circles:
                ax.plot(current * np.cos(angle), current * np.sin(angle), "--", color=style.theme()["muted"],
                        label=tr("상전류 정격", "Phase-current rating") if not circles else None, lw=.9)
                circles.add(current)
            box = tuple(limits.get(k) for k in ("ID_MIN", "ID_MAX", "IQ_MIN", "IQ_MAX"))
            if all(_valid(v) for v in box) and box not in boxes:
                x0, x1, y0, y1 = box
                ax.plot([x0, x1, x1, x0, x0], [y0, y0, y1, y1, y0], ":", color=style.ACCENT,
                        label=tr("선언한 전류 범위", "Declared current domain") if not boxes else None, lw=.9)
                boxes.add(box)
        ax.axhline(0, color=style.theme()["muted"], lw=.5, zorder=0)
        ax.axvline(0, color=style.theme()["muted"], lw=.5, zorder=0)
    else:
        ax.set(xlabel=tr("기계 속도 [rpm]", "Mechanical speed [rpm]"), ylabel=tr("축 토크 [N·m]", "Shaft torque [N·m]"))
    ax.set_title(tr("계산한 운전점", "Computed operating points") + f" · {len(coords)} / {len(r.get('conditions', []))}")
    if coords:
        ax.legend()
    else:
        ax.text(.5, .5, tr("이 기록에는 운전점 증거가 없습니다.", "No operating-point witness in this record."),
                transform=ax.transAxes, ha="center")


def _design_plot(ax, r, key):
    metric, offset = key.split("/")
    start = int(offset)
    rows = r["candidates"][start:start + PAGE_SIZE]
    for i, c in enumerate(rows, start):
        span = c["intervals"].get(metric)
        if span is None:
            ax.text(.01, i, tr("미평가", "Unassessed"), transform=ax.get_yaxis_transform(), va="center")
        else:
            color = style.VERDICT.get(c["verdict"], style.ACCENT)
            ax.plot(span, [i, i], "o-", color=color, lw=2.5, ms=5)
    ax.set_yticks(range(start, start + len(rows)), [f"{c['id']} · {_status(c['verdict'])}" for c in rows])
    ax.set_ylim(start + len(rows) - .5, start - .5)
    ax.set_xlabel(_axis_label(METRICS[metric]))
    ax.set_title(tr("설계별 최악 운전점의 범위", "Worst operating point across joint realisations"))
    ax.grid(False, axis="y")


def _tsr(r, key):
    selected = key.split("/")
    return (next((t for t in r.get("evaluation", {}).get("tsr", []) if t["id"] == selected[1]), None)
            if len(selected) > 1 and selected[0] == "tsr" else None)


def _series(r, key):
    """Use the stored TSR window or the same quantity definition as its evaluator."""
    tsr = _tsr(r, key)
    trace = r["trace"]
    n = len(trace.get("t", []))

    def signal(channel):
        values = np.asarray(trace.get(channel, []), dtype=float)
        return values if values.shape == (n,) else np.full(n, np.nan)

    if tsr is None:
        comp, ko, en = COMPANION[key]
        ctx = [(tr(ko, en), signal(comp))] if comp in trace else []
        return TRACE[key], [(tr("물리값", "Physical"), signal(key)), *ctx], key == "bridge_actual"
    criterion = tsr["criterion"]
    selection = key.split("/")
    if len(selection) == 3:
        criterion = criterion["conditions"][int(selection[2])]
    qty = criterion.get("quantity")
    if tsr["type"] == "torque_window":
        window = r.get("evaluation", {}).get("windows", {}).get(tsr["id"], {})
        return TRACE["T_shaft"], [(tr("축 토크", "Shaft"), signal("T_shaft")),
                                  *[(tr("하한", "Lower") if k == "lo" else tr("상한", "Upper"), window[k])
                                    for k in ("lo", "hi") if k in window]], False
    if qty and qty != "bridge_in":
        initial_speed = r["scenario"].get("speed_rpm")
        if initial_speed is None:
            speeds = signal("speed_rpm")
            initial_speed = speeds[0] if len(speeds) else math.nan
        sign = np.sign(initial_speed) if initial_speed != 0 else 1
        return QUANTITY[qty], [(tr("평가량", "Evaluated"), quantity_signal(qty, signal, sign))], False
    return _series(r, "bridge_actual")  # show the actuation context; the verdict and its physical evidence stay separate


def _protection_plot(ax, r, key):
    if key.startswith("compare/"):
        channel = key.split("/")[1]
        for candidate, t, values, row in _comparison_traces(r, channel):
            breaks = _trace_breaks(r, t)
            ax.plot(np.insert(t, breaks, np.nan), np.insert(values, breaks, np.nan),
                    label=candidate + " · " + _status(row["overall"]), lw=1.4)
        ax.set(xlabel=tr("시나리오 시간 [ms]", "Scenario time [ms]"), ylabel=_axis_label(TRACE[channel]))
        ax.legend(fontsize="small")
        return
    label, series, discrete = _series(r, key)
    t = np.asarray(r["trace"]["t"]) * 1000
    breaks = _trace_breaks(r, t)
    plot_t = np.insert(t, breaks, np.nan)
    for i, (name, values) in enumerate(series):
        observed = np.ma.masked_invalid(np.insert(np.asarray(values, dtype=float), breaks, np.nan))
        ax.plot(plot_t, observed, label=name, linestyle="-" if i == 0 else "--",
                drawstyle="steps-post" if discrete else "default", lw=1.4, alpha=.9)
    req = _tsr(r, key)
    if req:
        evidence = req.get("evidence") or {}
        if req["type"] == "bound" and "window_s" in evidence:
            a, b = evidence["window_s"]
            for name in ("min", "max"):
                val = req["criterion"].get(name)
                if _valid(val):
                    ax.hlines(val, a * 1000, b * 1000, colors="#cf222e", linestyles="dashed", label=name)
        if len(key.split("/")) == 3 and len(t):
            cond = req["criterion"]["conditions"][int(key.split("/")[2])]
            for side in ("min", "max"):
                if _valid(cond.get(side)):
                    ax.axhline(cond[side], color="#cf222e", ls="--", label=side)
        for name, title in (("t_violation_s", tr("위반 시작", "Violation")), ("t_safe_s", tr("안전 조건 진입", "Safe entry"))):
            if _valid(req.get(name)):
                ax.axvline(req[name] * 1000, color="#cf222e", ls=":", label=title)
        ax.set_title(f"{req['id']} · {_status(req['verdict'])}")
    events = r.get("events", [])
    for i, (kind, (ko, en, color)) in enumerate(EVENTS.items()):
        moments = [e["t"] * 1000 for e in events if e["kind"] == kind]
        if moments:
            ax.plot(moments, [.98 - i * .045] * len(moments), ls="", marker="|", ms=9, color=color,
                    transform=ax.get_xaxis_transform(), label=tr(ko, en))
    ax.set(xlabel=tr("시나리오 시간 [ms]", "Scenario time [ms]"), ylabel=_axis_label(label))
    if discrete:
        ticks = sorted({int(v) for _, values in series for v in values if _valid(v)})
        ax.set_yticks(ticks, [BRIDGE.get(v, str(v)) for v in ticks])
    ax.legend(loc="best", ncols=2, fontsize="x-small")


def _comparison_traces(r, channel):
    for row in r["comparison"]["rows"]:
        name = row["candidate"]
        name = tr("설정된 보호 전략", "Configured policy") if name == "policy" else reaction_label(name)
        trace = row["trace"]
        yield name, np.asarray(trace["t"]) * 1000, np.asarray(trace[channel], dtype=float), row


def _trace_breaks(r, ms):
    step = r.get("precision", {}).get("h_max_s")
    return np.flatnonzero(np.diff(ms) > step * 1000 + 1e-9) + 1 if _valid(step) else []


def _obs_points(r, key):
    fields = (["v_terminal_V"] if key == "observed" else ["baseline_residual_V", "calibrated_residual_V"])
    return [(row["i_dc_A"], row[field], (row, field)) for row in r.get("rows", [])
            for field in fields if _valid(row.get(field))]


def _corr_plot(ax, r, key):
    rows = _obs_points(r, key)
    for split, shape in (("fit", "o"), ("holdout", "s")):
        split_name = tr("보정", "Fit") if split == "fit" else tr("독립 검증", "Holdout")
        for field, name, color in [
            ("v_terminal_V", tr("관측값", "Observed"), style.ACCENT),
            ("baseline_residual_V", tr("기준", "Baseline"), "#b57f28"),
            ("calibrated_residual_V", tr("보정 후", "Fitted"), style.ACCENT),
        ]:
            shown = [(x, y) for x, y, (row, f) in rows if row["split"] == split and f == field and not row["excluded"]]
            if shown:
                ax.scatter(*zip(*shown), marker=shape, facecolors="none" if split == "fit" else color,
                           edgecolors=color, label=f"{split_name} · {name}", zorder=3)
    excluded = [row for row in r.get("rows", []) if row["excluded"]]
    if key == "observed" and excluded:
        ax.scatter([row["i_dc_A"] for row in excluded], [row["v_terminal_V"] for row in excluded],
                   marker="x", color=style.theme()["muted"], label=tr("평가 제외", "Excluded"))
    if key == "residual":
        limit = r["settings"]["acceptance_V"]
        ax.axhspan(-limit, limit, alpha=.12, color=style.VERDICT["PASS"], label=tr("허용 구간", "Acceptance"))
    ax.set_xlabel(tr("팩 방전 방향 전류 [A]", "Pack current, positive discharge [A]"))
    ax.set_ylabel(tr("관측 단자전압 [V]", "Observed terminal voltage [V]") if key == "observed" else
                  tr("관측 − 예측 [V]", "Observed − predicted [V]"))
    ax.set_title(f"{r.get('origin','')} · {r.get('source','')} · " +
                 tr(f"평가 제외 {len(excluded)}점", f"{len(excluded)} observations excluded"))
    if ax.get_legend_handles_labels()[0]:
        ax.legend(loc="best", ncols=2, fontsize="x-small")


def draw(figure, run, key, duty_selection=None):
    figure.clear()
    ax = figure.add_subplot(111)
    if run["kind"] == "duty_envelope":
        return duty_plot.draw(ax, run, key, duty_selection)
    if run["kind"] == "bus_energy" or key == "customer_torque":
        return decision_plot.draw(ax, run, key)
    r = run["result"]
    {"requirement": _req_plot, "experiment": _design_plot,
     "protection": _protection_plot, "correlation": _corr_plot}[run["kind"]](ax, r, key)


def inspect_point(run, key, x, y):
    if not _valid(x) or not _valid(y):
        return ""
    if run["kind"] == "duty_envelope":
        if key.startswith("trace/"):
            from . import duty_trace
            return duty_trace.inspect(run, key, x, y)
        return duty_plot.inspect(duty_plot.hit(run, key, x, y))
    if run["kind"] == "bus_energy" or key == "customer_torque":
        return decision_plot.inspect(run, key, x, y)
    r, kind = run["result"], run["kind"]
    if kind == "experiment":
        metric, start = key.split("/")
        i = round(y)
        if not int(start) <= i < min(len(r["candidates"]), int(start) + PAGE_SIZE):
            return ""
        c = r["candidates"][i]
        bounds = c["intervals"][metric]
        shown = tr("목적 지표 미평가", "Objective unassessed") if bounds is None else " … ".join(map(_fmt, bounds))
        witnesses = (f"{state} @ {row['point']} = {_fmt(row['value'])}" for state, row in
                     c.get("objective_witnesses", {}).get(metric, {}).items())
        return f"{c['id']} · {_status(c['verdict'])} · {_axis_label(METRICS[metric])} {shown}\n{c['reason']} · " + " / ".join(witnesses)
    if kind == "requirement":
        c = _nearest(_witnesses(r, key), x, y)
        if c is None:
            return r.get("summary", "")
        sc = c["scenario"]
        binding = [f"{v['name']} · {_fmt(v['demand'])} / {_fmt(v['limit'])} {v['unit']}"
                   for v in c["constraints"] if v["state"] in ("ACTIVE", "VIOLATED")]
        return (f"{sc['scenario_id']} · {_fmt(sc['speed_rpm_mechanical'])} rpm · "
                f"{_fmt(sc['Vdc_V_inverter_dc_terminal'])} V · id {_fmt(c['id_peak_A'])} A · iq {_fmt(c['iq_peak_A'])} A · "
                f"{_fmt(c['shaft_torque_Nm'])} N·m\n{_status(c['verdict'])} · {c['detail']} · " + " / ".join(binding))
    if kind == "correlation":
        found = _nearest(_obs_points(r, key), x, y)
        if found is None:
            return r.get("summary", "")
        row, field = found
        return (f"{row['run']} · {row['split']} · CSV #{row['line']} · {_fmt(row['i_dc_A'])} A · "
                f"{_fmt(row[field])} V ({field})\n{r['conditions']} · {row['excluded'] or r['source']}")
    if key.startswith("compare/"):
        channel = key.split("/")[1]
        near = []
        for name, times, values, row in _comparison_traces(r, channel):
            if not len(times) or not times[0] <= x <= times[-1]:
                continue
            j = int(np.argmin(abs(times - x)))
            if _valid(values[j]):
                near.append((abs(values[j] - y), name, times[j], values[j], row))
        if not near:
            return tr("이 시각에 관측된 보호 후보가 없습니다.", "No candidate observation at this time.")
        _, name, when, value, row = min(near, key=lambda item: item[0])
        return (f"{name} · {_fmt(when)} ms · {_fmt(value)} {TRACE[channel][2]} · {_status(row['overall'])}\n" +
                ", ".join(row.get("failing", []) + row.get("unknown", [])))
    t = r["trace"]["t"]
    if not len(t):
        return ""
    j = bisect.bisect_left(t, x * 0.001)
    i = min({max(0, min(len(t) - 1, j - 1)), min(len(t) - 1, j)}, key=lambda n: abs(t[n] * 1000 - x))
    h = r.get("precision", {}).get("h_max_s")
    if (0 < j < len(t) and _valid(h) and t[j] - t[j - 1] > h + 1e-12 and abs(t[i] * 1000 - x) > 1e-9):
        return tr("관측 공백", "Observation gap") + f" · {_fmt(t[j-1] * 1000)} … {_fmt(t[j] * 1000)} ms"
    label, series, _ = _series(r, key)
    readout = " · ".join(f"{name} {_fmt(values[i])} {label[2]}" for name, values in series)
    sample = f"{_fmt(t[i] * 1000)} ms · {readout}"
    req = _tsr(r, key)
    if req:
        sample += f"\n{req['id']} · {_status(req['verdict'])} · {req['detail']}"
    else:
        quantities_for = {"v_dc": {"v_dc"}, "T_shaft": {"torque", "torque_brake", "torque_abs"},
                          "i_a": {"i_phase_abs"}, "bridge_actual": {"bridge_in"}}
        matched = []
        for tsr in r.get("evaluation", {}).get("tsr", []):
            c = tsr["criterion"]
            signals = {c.get("quantity"), *(condition.get("quantity") for condition in c.get("conditions", []))}
            if tsr["type"] == "torque_window":
                signals.add("torque")
            if signals & quantities_for.get(key, set()):
                matched.append(f"{tsr['id']} ({_status(tsr['verdict'])})")
        if matched:
            sample += "\n" + tr("연결된 요구", "Linked requirements") + " · " + ", ".join(matched)
    events = [e for e in r.get("events", []) if e["kind"] in EVENTS]
    if events:
        ev = min(events, key=lambda e: abs(x - e["t"] * 1000))
        simultaneous = [e for e in events if e["t"] == ev["t"]]
        sample += "\n" + tr("가장 가까운 사건", "Nearest event") + f" · {_fmt(ev['t'] * 1000)} ms · "
        sample += " / ".join(f"{e['source']} · {e['text']}" for e in simultaneous)
    return sample


def columns(run, key, duty_selection=None):
    """Plotted observations for PlotPanel's CSV export, with their original identities."""
    r, kind = run["result"], run["kind"]
    if kind == "duty_envelope":
        return duty_plot.columns(run, key, duty_selection)
    if kind == "bus_energy" or key == "customer_torque":
        return decision_plot.columns(run, key)
    if kind == "experiment":
        metric, start = key.split("/")
        rows = r["candidates"][int(start):int(start) + PAGE_SIZE]
        data = {"candidate": [c["id"] for c in rows], "constraint_verdict": [c["verdict"] for c in rows],
                "direction": [r["objectives"][metric]] * len(rows)}
        for side, i in (("min", 0), ("max", 1)):
            data[f"{side}_{metric}"] = [None if c["intervals"][metric] is None else c["intervals"][metric][i]
                                         for c in rows]
    elif kind == "requirement":
        rows = r.get("conditions", [])
        data = {"scenario": [c["scenario"]["scenario_id"] for c in rows], "verdict": [c["verdict"] for c in rows],
                "speed_rpm_mechanical": [c["scenario"]["speed_rpm_mechanical"] for c in rows]}
        for name in ("id_peak_A", "iq_peak_A", "shaft_torque_Nm"):
            data[name] = [c[name] for c in rows]
    elif kind == "correlation":
        names = ("line", "run", "split", "excluded", "i_dc_A", "ocv_V", "v_terminal_V",
                 "baseline_residual_V", "calibrated_residual_V")
        data = {name: [row.get(name) for row in r["rows"]] for name in names}
    elif key.startswith("compare/"):
        channel = key.split("/")[1]
        data = {"candidate_id": [], "candidate": [], "verdict": [], "t_ms": [], _axis_label(TRACE[channel]): []}
        for name, times, values, row in _comparison_traces(r, channel):
            data["candidate_id"].extend([row["candidate"]] * len(times))
            data["candidate"].extend([name] * len(times))
            data["verdict"].extend([row["overall"]] * len(times))
            data["t_ms"].extend(times)
            data[_axis_label(TRACE[channel])].extend(values)
    else:
        label, series, _ = _series(r, key)
        data = {"t_ms": np.asarray(r["trace"]["t"]) * 1000}
        data.update({f"{key} {name} [{label[2]}]": values for name, values in series})
    n = len(next(iter(data.values())))
    return {"run_id": [run.get("id", "")] * n, **data}
