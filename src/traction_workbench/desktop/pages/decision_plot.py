"""Plot only samples stored in the selected run, including both sides of switching events."""
import numpy as np

from ...i18n import tr


def quantities(run):
    result = run["result"]
    if run["kind"] == "protection":
        return [(tr("고객 출력 토크와 인수 범위", "Delivered torque and acceptance band"), "customer_torque")
                ] if result.get("output_service", {}).get("trace", {}).get("time_after_event_ms") else []
    keys = []
    for i, candidate in enumerate(result.get("candidates", [])):
        for j, case in enumerate(candidate["runs"]):
            if case.get("trace"):
                label = f"{candidate['name']} · {case['corner']} · "
                keys.append((label + tr("DC 링크 전압", "DC link voltage"), f"voltage/{i}/{j}"))
                keys.append((label + tr("포트 전력", "Port powers"), f"power/{i}/{j}"))
    return keys


def _data(run, key):
    if key == "customer_torque":
        service = run["result"]["output_service"]
        trace = service["trace"]
        return trace["time_after_event_ms"], {service["port"]: trace["delivered_torque_Nm"]}, "N·m"
    field, i, j = key.split("/")
    case = run["result"]["candidates"][int(i)]["runs"][int(j)]
    trace = case["trace"]
    times = [s["t_ms"] for s in trace]
    if field == "voltage":
        return times, {"DC link": [s["V"] for s in trace]}, "V"
    ports = {p["id"]: [s["port_W"][p["id"]] for s in trace] for p in case["ports"]}
    return times, ports, "W"


def draw(ax, run, key):
    times, channels, unit = _data(run, key)
    for label, values in channels.items():
        ax.plot(times, values, label=label, linewidth=1.4)
    if key.startswith("voltage/"):
        inputs = run["task"]["input"]
        for boundary in ("min_V", "max_V"):
            ax.axhline(inputs[boundary], color="#a84235", linestyle="--", linewidth=1.1)
    if key == "customer_torque":
        contract = run["task"]["input"]["output_service"]
        if contract["mode"] == "opening":
            lo, hi = contract["safe_band_Nm"]
            ax.axvline(contract["deadline_ms"], color="#a84235", linestyle="--", label=tr("도달 시한", "Deadline"))
        else:
            lo, hi = (contract["target_Nm"] - contract["tolerance_Nm"], contract["target_Nm"] + contract["tolerance_Nm"])
        ax.axhspan(lo, hi, color="#26916a", alpha=.14, label=tr("허용 토크", "Acceptance band"))
        ax.axvline(0, color="#575c62", linewidth=.8)
    ax.set_xlabel(tr("기준 사건 이후 시간 (ms)", "Time from event (ms)") if key == "customer_torque" else tr("시간 (ms)", "Time (ms)"))
    ax.set_ylabel({"V": tr("커패시터 단자 전압 (V)", "Capacitor terminal voltage (V)"),
                   "W": tr("공통 버스 유입 전력 (W)", "Power into common bus (W)"),
                   "N·m": tr("공급축 토크 (N·m)", "Delivered shaft torque (N·m)")}[unit])
    ax.legend(fontsize="x-small", ncols=2)


def columns(run, key):
    times, channels, unit = _data(run, key)
    data = {"run_id": [run["id"]] * len(times), "t_ms": times}
    if key != "customer_torque":
        _, i, j = key.split("/")
        design = run["result"]["candidates"][int(i)]
        case = design["runs"][int(j)]
        data.update(candidate=[design["name"]] * len(times), corner=[case["corner"]] * len(times),
                    side=[sample["side"] for sample in case["trace"]])
    return {**data, **{f"{label} [{unit}]": values for label, values in channels.items()}}


def inspect(run, key, x, y):
    times, channels, unit = _data(run, key)
    if not times or not times[0] <= x <= times[-1]:
        return tr("관측 범위 밖", "Outside recorded samples")
    difference = abs(np.asarray(times) - x)
    indices = np.flatnonzero(difference == difference.min())
    _, i, label = min((abs(values[i]-y), i, label) for label, values in channels.items() for i in indices)
    return f"{times[i]:.7g} ms · {label} · {channels[label][i]:.7g} {unit}"
