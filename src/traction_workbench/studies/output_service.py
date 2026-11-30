"""Customer torque at an actual fault event, using the original transient plant samples.

Times in the engine trace are seconds, shaft torque is signed N·m, and speed is
mechanical rpm. Timing bounds bracket threshold crossings by adjacent samples.
A reducer output is a quasi-static projection of that trajectory, not a
torsion / backlash simulation. Nothing in this study qualifies hardware.
"""

from __future__ import annotations

import copy
import math

import numpy as np

from .. import api
from ..errors import InputValidationError
from ..extensions.faultsim.engine import EVENT_BATCH_TOLERANCE_S
from ..extensions.faultsim.study import scenario_digest
from ..identity import content_sha256
from ..parsers import reducer_from_dict
from ..project import Project
from ..validation import finite, interval


_COMMON = {"mode", "port", "basis", "max_sample_gap_ms", "oil_temp_C"}
_OPEN = {"safe_band_Nm", "deadline_ms", "hold_ms"}
_PULSE = {"target_Nm", "tolerance_Nm", "max_interruption_ms", "observe_ms", "prehold_ms"}
_TOL_MS = EVENT_BATCH_TOLERANCE_S * 1000


def example(mode="opening", *, port="motor_shaft", target_Nm=-80., oil_temp_C=None):
    """Editable synthetic screening contract. The customer owns the band, deadline and allowed interruption."""
    body = {"mode": mode, "port": port, "basis": "합성 인수 조건 · 고객 기준으로 변경", "max_sample_gap_ms": .05}
    if oil_temp_C is not None:
        body["oil_temp_C"] = oil_temp_C
    if mode == "opening":
        return {**body, "safe_band_Nm": [-10., 10.], "deadline_ms": 10., "hold_ms": 2.}
    if mode == "sensor_pulse":
        return {**body, "target_Nm": target_Nm, "tolerance_Nm": 5., "max_interruption_ms": .5,
                "observe_ms": 10., "prehold_ms": .25}
    raise InputValidationError("opening 또는 sensor_pulse 모드를 선택하세요.", field="output_service.mode")


def _number(c, key):
    return finite("output_service." + key, c.get(key))


def validate(contract):
    if not isinstance(contract, dict) or contract.get("mode") not in ("opening", "sensor_pulse"):
        raise InputValidationError("개방 또는 센서 펄스의 출력 요구를 선택하세요.", field="output_service.mode")
    mode = contract["mode"]
    fields = _OPEN if mode == "opening" else _PULSE
    if set(contract) - (_COMMON | fields):
        raise InputValidationError("출력 토크에는 N·m, 시간에는 ms를 사용하고 불필요한 필드를 제거하세요.", field="output_service")
    if any(not isinstance(contract.get(k), str) or not contract[k].strip() for k in ("port", "basis")):
        raise InputValidationError("실제 출력 포트와 판정 기준의 출처를 입력하세요.", field="output_service")
    if "oil_temp_C" in contract:
        _number(contract, "oil_temp_C")
        if contract["port"] == "motor_shaft":
            raise InputValidationError("유온은 감속기 출력 투영에만 적용합니다.", field="output_service.oil_temp_C")
    numbers = (fields - {"safe_band_Nm"}) | {"max_sample_gap_ms"}
    for key in numbers:
        value = _number(contract, key)
        if key != "target_Nm" and (value < 0 or key in ("observe_ms", "prehold_ms", "max_sample_gap_ms") and value == 0):
            raise InputValidationError("허용 시간·여유와 양의 관측/유지시간을 확인하세요.", field="output_service." + key)
    if mode == "opening":
        if not isinstance(contract.get("safe_band_Nm"), (tuple,list)):
            raise InputValidationError("최소·최대 토크 두 수치가 필요합니다.", field="output_service.safe_band_Nm")
        interval("output_service.safe_band_Nm", contract.get("safe_band_Nm"))
        finite("output_service.window_ms", _number(contract, "hold_ms") + _number(contract, "deadline_ms"))
    return contract


class _Unavailable(ValueError):
    pass


def _signal(trace, key, length=None, selection=None):
    raw = trace.get(key)
    if not isinstance(raw, (list, tuple, np.ndarray)):
        raise _Unavailable(f"원본 물리 채널 {key}의 표본이 없습니다.")
    if length is not None and len(raw) != length:
        raise _Unavailable(f"{key}의 표본 수가 시간축과 다릅니다.")
    try:
        series = np.asarray(raw if selection is None else raw[selection])
    except (ValueError, TypeError, IndexError):
        raise _Unavailable(f"{key}의 원본 표본 형식을 확인하세요.") from None
    if series.ndim != 1 or not series.size or series.dtype.kind not in "fiu" or not np.isfinite(series).all():
        raise _Unavailable(f"{key}의 시간축, 수치형 단위 또는 유한한 물리 표본을 확인하세요.")
    return series.astype(float, copy=False)


def _event_time(run, mode):
    events = run.get("events")
    if not isinstance(events, list) or any(not isinstance(e, dict) for e in events):
        raise _Unavailable("물리 이벤트 기록이 누락되었습니다.")
    if mode == "opening":
        injected = [e for e in events if e.get("kind") == "fault" and e.get("source") == "battery_disconnect"]
        actual = []
        for event in events:
            if event.get("kind") != "plant" or event.get("source") != "contactor":
                continue
            legacy_open = str(event.get("text", "")).startswith("main contactor open (")
            if "contactor_closed" in event:
                if event["contactor_closed"] is False and (legacy_open or not event.get("text")):
                    actual.append(event)
                elif legacy_open or event["contactor_closed"] is False:
                    raise _Unavailable("주접촉기 실제 상태와 개방 이벤트 설명이 일치하지 않습니다.")
            elif legacy_open:
                actual.append(event)
        if len(injected) != 1 or len(actual) != 1:
            raise _Unavailable("고장 주입과 실제 주접촉기 개방이 각각 한 번 관측되어야 합니다.")
        anchor = _timestamp(actual[0])
        if abs(anchor - _timestamp(injected[0])) > EVENT_BATCH_TOLERANCE_S:
            raise _Unavailable("주접촉기의 물리 개방과 지정한 고장 주입의 시각이 일치하지 않습니다.")
        return anchor, None
    pulse = []
    for event in events:
        if event.get("kind") == "fault" and event.get("source") == "sensor":
            definition = event.get("fault")
            params = definition.get("params") if isinstance(definition, dict) else None
            if not isinstance(params, dict):
                raise _Unavailable("센서 주입 대상, 모드, 지속시간의 원본 이벤트 기록이 필요합니다.")
            if params.get("target") == "vdc_monitor" and params.get("mode") == "offset":
                pulse.append(event)
    if len(pulse) != 1:
        raise _Unavailable("Vdc 모니터의 유일한 센서 펄스 주입을 식별할 수 없습니다.")
    return _timestamp(pulse[0]), pulse[0]


def _timestamp(event):
    t = event.get("t")
    if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t):
        raise _Unavailable("이벤트의 실제 시각(s)을 확인하세요.")
    return t


def _output(trace, t, selection, contract, project, evidence):
    shaft = _signal(trace, "T_shaft", len(t), selection)
    if contract["port"] == "motor_shaft":
        evidence["qualification"] = "동역학 플랜트의 실제 모터 기계축 토크"
        return shaft
    if not project.has("driveline"):
        raise _Unavailable("지정한 출력 포트까지의 감속기 모델을 연결하세요.")
    reducer = reducer_from_dict(project.reducer())
    if contract["port"] != reducer.output_boundary:
        raise _Unavailable("지정한 포트가 프로젝트 감속기의 출력축과 일치하지 않습니다.")
    oil = contract.get("oil_temp_C")
    if oil is None:
        raise _Unavailable("감속기 출력 환산에 적용할 유온(°C)이 필요합니다.")
    speed = _signal(trace, "speed_rpm", len(t), selection)
    if np.any(np.signbit(speed[1:]) != np.signbit(speed[:-1])):
        raise _Unavailable("표본 사이에서 회전 방향이 바뀝니다. 영속도 정지 토크의 전달 모델 또는 출력축 계측이 필요합니다.")
    output = []
    for rpm, torque in zip(speed, shaft):
        point = reducer.output_from_motor(rpm, torque, float(oil))
        if point["status"] != "DEFINED" or point.get("T_o_Nm") is None:
            raise _Unavailable("감속기 모델로 해당 운전점의 출력 토크를 결정할 수 없습니다. " + point["reason"])
        output.append(point["T_o_Nm"])
    evidence.update(qualification="모델의 각 모터축 표본을 고정 기어의 양방향 손실로 준정적 환산. "
                                  "축 비틀림·백래시를 포함한 실제 과도 출력은 출력축 계측 필요.",
                    reducer_sha256=content_sha256(reducer), ratio_motor_over_output=reducer.ratio, oil_temp_C=float(oil))
    return np.asarray(output)


def _pulse_truth(run, project, pulse, stop_ms, monitor, evidence, selection):
    section = api.fault_section(project, run["scenario"].get("overrides"))
    candidates = [m for m in section["mechanisms"] if m.get("kind") == "overvoltage_sw"]
    monitor = monitor or (run.get("sensor_pulse") or {}).get("monitor")
    selected = [m for m in candidates if monitor is None or m["id"] == monitor]
    if len(selected) != 1:
        raise _Unavailable("실제 Vdc의 과전압과 센서 펄스를 비교할 소프트웨어 감시기를 식별하세요.")
    chosen = selected[0]
    start = _timestamp(pulse)
    stop = start + stop_ms / 1000
    events = [e for e in run["events"] if _timestamp(e) <= stop + EVENT_BATCH_TOLERANCE_S]
    if any(e.get("kind") == "fault" and e != pulse and e.get("source") != "mechanism_disabled" for e in events):
        raise _Unavailable("다른 고장 주입이 함께 있어 센서 펄스에 의한 출력 중단을 분리할 수 없습니다.")
    if any(e.get("kind") == "detection" and (e.get("source") != chosen["id"] or _timestamp(e) < start - EVENT_BATCH_TOLERANCE_S)
           for e in events):
        raise _Unavailable("선행 또는 다른 검출도 발생하여 센서 펄스만의 토크 영향을 분리할 수 없습니다.")
    if any(e.get("kind") == "plant" and e.get("source") == "contactor" for e in events):
        raise _Unavailable("센서 펄스 전후에 접촉기 상태 변화가 관측되었습니다.")
    duration = (pulse.get("fault") or {}).get("params", {}).get("duration_s")
    clears = [e for e in events if e.get("kind") == "fault_cleared" and e.get("source") == "sensor" and
              e.get("fault") == pulse.get("fault")]
    if (not isinstance(duration, (float, int)) or isinstance(duration, bool) or not math.isfinite(duration) or duration <= 0 or
            len(clears) != 1 or abs(_timestamp(clears[0]) - start - duration) > EVENT_BATCH_TOLERANCE_S):
        raise _Unavailable("실제 펄스 해제 시각과 전체 주입 구간을 관측창 안에 포함하세요.")
    threshold = chosen["params"]["threshold_V"]
    detection = next((_timestamp(e) for e in events if e.get("kind") == "detection" and e.get("source") == chosen["id"]), None)
    through = detection if detection is not None else stop
    times = _signal(run["trace"], "t")
    command = _signal(run["trace"], "T_request", len(times), selection)
    if np.any(command != command[0]):
        raise _Unavailable("같은 관측창에서 운전자 요구도 변했습니다. 지시치를 고정하거나 대조 시험을 연결하세요.")
    evidence["fixed_driver_request_Nm"] = float(command[0])
    evidence["attribution"] = "펄스가 있는 운전점의 서비스 판정. 동일 조건의 0 V 대조 시험과 함께 원인을 해석하세요."
    i = int(times.searchsorted(start - EVENT_BATCH_TOLERANCE_S))
    # Include the observation immediately following the end of the voltage check when the end is between samples.
    # No threshold-crossing voltage is discarded at the customer's window boundary.
    j = min(len(times)-1, int(times.searchsorted(through - EVENT_BATCH_TOLERANCE_S)))
    peak = float(_signal(run["trace"], "v_dc", len(times), slice(i, j+1)).max())
    last = int(times.searchsorted(stop + EVENT_BATCH_TOLERANCE_S, side="right"))
    bridge = _signal(run["trace"], "bridge_actual", len(times), slice(i-1, last))
    evidence.update(pulse_duration_ms=duration * 1000, physical_dc_peak_before_detection_V=peak,
                    monitor_threshold_V=threshold, monitor=chosen["id"], pulse_detected=detection is not None,
                    physical_bridge_changed=bool(np.any(bridge[1:] != bridge[0])))
    if peak >= threshold:
        raise _Unavailable("실제 DC 단자 전압도 감시 한계에 도달했습니다. 센서 단독 오동작으로 귀속할 수 없습니다.")


def _groups(mask):
    start = None
    for i, yes in enumerate(mask):
        if yes and start is None:
            start = i
        elif not yes and start is not None:
            yield start, i - 1
            start = None
    if start is not None:
        yield start, len(mask) - 1


def _opening(times, torque, c, evidence):
    lo, hi = interval("safe_band_Nm", c["safe_band_Nm"])
    deadline, hold = _number(c, "deadline_ms"), _number(c, "hold_ms")
    inside = (torque >= lo) & (torque <= hi)
    for i, j in _groups(inside):
        entry = max(0., float(times[i]))
        observed_hold = float(times[j]) - entry
        if entry <= deadline + _TOL_MS and observed_hold + _TOL_MS >= hold:
            evidence.update(entry_bounds_ms=[max(0., float(times[max(0, i-1)])), entry], hold_observed_ms=observed_hold)
            return "PASS", "실제 개방 이후 지정 시한 안에 출력 토크가 안전대에 진입해 요구 시간 동안 관측됐습니다."
    # Even an unobserved crossing must fit between two observed outside-band samples.
    # No interpolated crossing is promoted to evidence at the deadline or hold boundary.
    end = deadline + hold
    bad = times[~inside & (times >= 0) & (times <= end)]
    edges = np.r_[0., bad, end]
    possible = any(a <= deadline + _TOL_MS and b-a + _TOL_MS >= hold for a, b in zip(edges[:-1], edges[1:]))
    if deadline == 0 and not inside[0]:
        possible = False
    groups = list(_groups(inside))
    if groups:
        i, j = max(groups, key=lambda pair: times[pair[1]] - times[pair[0]])
        # A brief visit is not the time an output entered and held the specified safe state.
        evidence.update(entry_bounds_ms=None, longest_observed_band_window_ms=[float(times[i]), float(times[j])],
                        hold_observed_ms=float(times[j] - times[i]))
    else:
        evidence.update(entry_bounds_ms=None, hold_observed_ms=0.)
    if possible:
        return "UNKNOWN", "시한 또는 유지시간 경계가 표본 사이에 걸립니다. 더 짧은 간격으로 재실행하세요."
    return "FAIL", "관측된 안전대 이탈 표본 때문에 지정한 시한과 유지시간을 함께 만족할 수 없습니다."


def _interrupt(times, torque, c, evidence):
    end = _number(c, "observe_ms")
    allowed = _number(c, "max_interruption_ms")
    deviation = np.abs(torque - _number(c, "target_Nm"))
    outside = deviation > _number(c, "tolerance_Nm")
    before = times < -_TOL_MS
    if before.sum() < 2 or np.any(outside[before]):
        raise _Unavailable("펄스 직전 유지 구간에서 고객의 원래 출력 토크가 안정적으로 공급됐는지 확인하세요.")
    times, outside, deviation = times[~before], outside[~before], deviation[~before]
    future = times <= end + _TOL_MS
    evidence["peak_deviation_Nm"] = float(deviation[future].max())
    longest = 0.
    for i, j in _groups(outside):
        longest = max(longest, min(end, float(times[j])) - max(0., float(times[i])))
    # An interruption, including one too short to hit a sample, can only fit between two in-band observations.
    good = times[~outside & future]
    edges = np.r_[0., good, end]
    upper = float(np.diff(edges).max())
    evidence["longest_interruption_bounds_ms"] = [longest, max(longest, upper)]
    if longest > allowed + _TOL_MS:
        return "FAIL", "출력 토크가 허용대를 벗어난 연속 관측 시간이 고객의 최대 중단 시간을 넘었습니다."
    if upper <= allowed + _TOL_MS:
        return "PASS", "지정한 관측창에서 출력 중단의 시간 상한이 고객의 허용 범위에 들었습니다."
    return "UNKNOWN", "출력 중단 시간의 표본 경계가 허용값에 걸립니다. 시간 해상도를 높여 다시 시험하세요."


def evaluate(run, contract, project, *, monitor=None):
    """Observe a saved complete protection result, or its native fault result, without rerunning the plant."""
    c = validate(contract)
    if not isinstance(project, Project):
        raise InputValidationError("원본 파형의 프로젝트가 필요합니다.", field="output_service.project")
    if isinstance(run, dict) and run.get("kind") == "protection":
        run = run.get("result")
    mode = c["mode"]
    evidence = {"time_channel": "t (s)", "torque_channel": "T_shaft (N·m)", "contract_sha256": content_sha256(c),
                "scope": "저장된 모델 표본과 명시한 해상도의 시간 경계. 표본 사이의 임의 파형·실측 성능은 별도 검증."}
    out = {"mode": mode, "port": c["port"], "contract": copy.deepcopy(c), "evidence": evidence, "trace": {}}
    try:
        if not isinstance(run, dict) or not isinstance(run.get("trace"), dict) or not isinstance(run.get("scenario"),dict):
            raise _Unavailable("원본 보호 플랜트의 시나리오 식별자와 파형이 필요합니다.")
        if scenario_digest(run["scenario"]) != run.get("scenario_digest"):
            raise _Unavailable("입력 시나리오와 원본 파형의 시나리오 식별자가 일치하지 않습니다.")
        if not run.get("project") or project.stale_sections(run["project"]):
            raise _Unavailable("원본 파형과 같은 설계·자료 개정의 프로젝트를 사용하세요.")
        tr = run["trace"]
        provided_units = run.get("trace_units", tr.get("units", {}))
        units = {"t": ("s",), "T_shaft": ("N·m","N*m","N m","Nm")}
        if mode == "sensor_pulse":
            units.update(T_request=units["T_shaft"], v_dc=("V",))
        if c["port"] != "motor_shaft":
            units["speed_rpm"] = ("rpm",)
        if not isinstance(provided_units, dict) or any(k in provided_units and provided_units[k] not in v
                                                      for k, v in units.items()):
            raise _Unavailable("원본 시간(s)·토크(N·m)·기계 속도(rpm)·물리 전압(V) 단위를 검증하세요.")
        times = _signal(tr, "t")
        if np.any(np.diff(times) <= 0):
            raise _Unavailable("원본 표본의 시간축이 엄격히 증가해야 합니다.")
        event, pulse = _event_time(run, mode)
        anchor = int(np.argmin(np.abs(times - event)))
        if anchor < 1 or abs(times[anchor]-event) > EVENT_BATCH_TOLERANCE_S:
            raise _Unavailable("관측된 물리 이벤트와 일치하는 원본 표본 및 직전 표본이 필요합니다.")
        end = _number(c, "observe_ms") if pulse else _number(c, "hold_ms") + _number(c, "deadline_ms")
        pre = _number(c, "prehold_ms") if pulse else 0.
        start_s, stop_s = event - pre / 1000, event + end / 1000
        exits = [_timestamp(e) for e in run["events"] if e.get("kind") == "out_of_model"]
        if ((run.get("status") != "completed" and not (run.get("status") == "stopped_out_of_model" and exits)) or
                any(t <= stop_s + EVENT_BATCH_TOLERANCE_S for t in exits)):
            raise _Unavailable("플랜트가 요청한 관측창 내에서 유효한 모델 범위를 벗어났습니다.")
        if times[0] > start_s + EVENT_BATCH_TOLERANCE_S or times[-1] < stop_s - EVENT_BATCH_TOLERANCE_S:
            raise _Unavailable("이벤트 전 조건과 고객이 지정한 관측창의 끝을 모두 포함해야 합니다.")
        first = max(0, int(times.searchsorted(start_s + EVENT_BATCH_TOLERANCE_S, side="right"))-1) if pulse else anchor
        last = min(len(times)-1, int(times.searchsorted(stop_s - EVENT_BATCH_TOLERANCE_S)))
        selection = slice(first, last+1)
        relative = (times[selection]-event)*1000
        relative[anchor-first] = 0.
        if len(relative) < 2 and end > 0:
            raise _Unavailable("관측창에 출력 상태와 경과 시간을 비교할 표본이 부족합니다.")
        gap = float(np.diff(relative).max()) if len(relative) > 1 else 0.
        evidence.update(event_time_s=event, requested_window_ms=[-pre, end], observed_window_ms=[float(relative[0]), float(relative[-1])],
                        max_observed_gap_ms=gap, sample_indices=[first,last], scenario_digest=run["scenario_digest"])
        if gap > _number(c, "max_sample_gap_ms") + _TOL_MS:
            raise _Unavailable("원본 표본 간격이 지정한 최대 간격을 초과합니다. 누락을 복원하거나 더 촘촘히 재실행하세요.")
        if (run.get("scenario") or {}).get("J_kgm2") is not None:
            speed = _signal(tr, "speed_rpm", len(times), selection)
            if np.any(speed != speed[0]):
                raise _Unavailable("가속 중에는 T_shaft = 전자기 토크 − 회전 손실이 합산 관성도 가속합니다. "
                                   "구분된 로터·부하 관성 모델 또는 공급축 토크 계측이 필요합니다.")
        torque = _output(tr, times, selection, c, project, evidence)
        if not np.isfinite(torque).all():
            raise _Unavailable("출력 포트 환산 중 유한한 물리 표본을 얻지 못했습니다.")
        evidence["max_abs_delivered_Nm"] = float(np.abs(torque).max())
        evidence["delivered_at_event_Nm"] = float(torque[anchor-first])
        out["trace"] = {"time_after_event_ms": relative.tolist(), "delivered_torque_Nm": torque.tolist()}
        evidence["output_trace_sha256"] = content_sha256(out["trace"])
        if pulse:
            _pulse_truth(run, project, pulse, end, monitor, evidence, selection)
            status, summary = _interrupt(relative, torque, c, evidence)
        else:
            status, summary = _opening(relative, torque, c, evidence)
    except _Unavailable as exc:
        status, summary = "UNKNOWN", str(exc)
    actions = {"PASS": "같은 포트의 실측 파형으로 요구 대역과 시간을 검증하세요.",
               "FAIL": "고객 요구와 운전점을 고정한 채 제어·보호 대안을 바꾸고 토크 파형을 비교하세요.", "UNKNOWN": summary}
    return {**out, "status": status, "summary": summary, "next_action": actions[status]}
