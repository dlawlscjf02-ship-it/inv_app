"""Hybrid energy balance at a supplier's common HV capacitor, using declared terminal powers.

Power is positive into the common node. Commands are right-continuous and are held only
through their source's validity time. A terminal's regulated current ceiling clips power
at I_max * V(t). A latched high-voltage detector can act after an explicit transport delay.
This experiment models controlled DC terminal powers; it does not infer passive diode,
contactor arc, direct-pack impedance, motor torque or hardware qualification from them.
"""
from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np
from scipy.integrate import solve_ivp
from scipy.optimize import brentq

from .. import progress
from ..errors import InputValidationError
from ..identity import content_sha256
from ..validation import finite, interval

MODES = {"driving", "parked_charging"}
KINDS = {"battery", "traction", "obc", "lv", "aux", "dump"}
SINKS = {"lv", "aux", "dump"}
OFF = {"open", "disabled"}
NODES, WEIGHTS = np.polynomial.legendre.leggauss(8)
LOW_NODES, LOW_WEIGHTS = np.polynomial.legendre.leggauss(4)


def example(mode="driving"):
    """Synthetic loss of a regulated HV sink, starting in balanced operation."""
    if not isinstance(mode, str) or mode not in MODES:
        raise InputValidationError("Select driving or parked_charging", field="mode")
    parked = mode == "parked_charging"
    horizon = 8.
    def port(pid, kind, amps, watts, **kw):
        return {"id": pid, "kind": kind, "basis": f"합성 {pid} HV 단자 전력·전류 제한 및 시각 가정 A",
                "current_limit_A": amps, "valid_until_ms": horizon, "must_deliver": False,
                "schedule": [{"at_ms": 0., "power_W": watts, "state": "connected"}], **kw}
    supplying = port("OBC", "obc", 20., 5610., controllable=True) if parked else port(
        "INV", "traction", 150., 50000., controllable=True,
        shaft_speed_rpm=6000., regen_efficiency=.95, passive_regen_W=0.)
    battery = port("BAT", "battery", 150., -4010. if parked else -50000.)
    battery["schedule"].append({"at_ms": 1., "power_W": 0., "state": "open"})
    ports = [supplying, battery, port("LV", "lv", 15., -1600. if parked else 0., controllable=True,
                                     available_absorb_W=2500.),
             port("DUMP", "dump", 100., 0., controllable=True, resistance_ohm=10.)]
    v0, vmin, vmax, trip = (401., 320., 455., 435.) if parked else (600., 450., 850., 720.)
    early = ({"obc_fraction": 1600/5610} if parked else {"regen_fraction": 0., "regen_torque_limit_Nm": 0.})
    return {"mode": mode, "basis": "합성 회로 A. 각 전력은 공통 HV 단자 기준이며 전류 제한기는 유효함. "
             "1 ms에 배터리 분기가 절연된다. 이 초기전압·유효 정전용량·허용 전압은 예제 조건이다.",
            "initial_V": v0, "min_V": vmin, "max_V": vmax, "valid_voltage_V": [250., 1500.],
            "capacitance_uF": 500., "horizon_ms": horizon, "min_regen_fraction": None, "ports": ports,
            "candidates": [{"name": "원설계 · 500 µF"}, {"name": "정전용량 2000 µF", "capacitance_uF": 2000.},
                           {"name": "검출 후 출력 제한", "trip_V": trip, "delay_ms": .3, **early},
                           {"name": "검출 후 흡수 부하", "trip_V": trip, "delay_ms": .3,
                            "sink_port": "DUMP", "sink_power_W": 4100. if parked else 50000.}],
            "corners": [{"name": "명목", "capacitance_factor": 1., "regen_factor": 1., "delay_add_ms": 0.},
                        {"name": "용량 −10% · 반응 지연 +0.2 ms" if parked else "용량 −10% · 회생 +5% · 반응 지연 +0.2 ms",
                         "capacitance_factor": .9,
                         "regen_factor": 1. if parked else 1.05, "delay_add_ms": .2}]}


def _fields(raw, keys, field):
    if not isinstance(raw, dict) or set(raw) - set(keys):
        raise InputValidationError("Expected an object with supported fields", field=field)
    return raw


def _num(x, label, *, low=None, high=None, positive=False):
    if x is None:
        return None
    n = finite(label, x)
    if (positive and n <= 0) or (low is not None and n < low) or (high is not None and n > high):
        raise InputValidationError("Value outside the allowed range", field=label)
    return n


def _records(value, name, key):
    if not isinstance(value, list) or not value:
        raise InputValidationError("Provide at least one named record", field=name)
    seen = set()
    for row in value:
        tag = row.get(key) if isinstance(row, dict) else None
        if not isinstance(tag, str) or not tag.strip() or tag != tag.strip() or tag in seen:
            raise InputValidationError("Provide distinct nonempty identifiers", field=f"{name}.{key}")
        seen.add(tag)
    return value


@dataclass(frozen=True)
class Port:
    id: str
    kind: str
    basis: str
    amps: float | None
    until: float | None
    schedule: tuple
    controllable: bool | None
    rpm: float | None
    efficiency: float | None
    passive: float | None
    must_deliver: bool
    resistance: float | None
    available_absorb: float | None


def _port(d):
    _fields(d, ("id", "kind", "basis", "current_limit_A", "valid_until_ms", "schedule", "controllable",
                "shaft_speed_rpm", "regen_efficiency", "passive_regen_W", "must_deliver", "resistance_ohm",
                "available_absorb_W"), "port")
    kind = d.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise InputValidationError("Unsupported HV port kind", field="kind")
    for key in ("controllable", "must_deliver"):
        if key in d and type(d[key]) is not bool:
            raise InputValidationError("Provide true or false", field=key)
    basis = d.get("basis", "")
    if not isinstance(basis, str):
        raise InputValidationError("Provide a source reference", field="port.basis")
    if "resistance_ohm" in d and kind != "dump":
        raise InputValidationError("Dump resistance belongs to the chopper branch", field="resistance_ohm")
    if "available_absorb_W" in d and kind not in {"battery", "dump", "lv"}:
        raise InputValidationError("Supply the HV-side acceptance of a load or storage path", field="available_absorb_W")
    if set(d) & {"shaft_speed_rpm", "regen_efficiency", "passive_regen_W"} and kind != "traction":
        raise InputValidationError("Motor-side inputs belong to a traction port", field="port")
    schedule = []
    if not isinstance(d.get("schedule", []), list):
        raise InputValidationError("Provide a time-ordered list", field="schedule")
    for e in d.get("schedule", []):
        _fields(e, ("at_ms", "power_W", "state"), "schedule[]")
        when = _num(e.get("at_ms"), "at_ms", low=0)
        if when is None or (schedule and when <= schedule[-1][0]):
            raise InputValidationError("Schedule times must be finite and strictly increasing", field="at_ms")
        state, power = e.get("state", "unknown"), _num(e.get("power_W"), "power_W")
        if not isinstance(state, str) or state not in {"connected", "open", "disabled", "unknown"}:
            raise InputValidationError("Unrecognized port state", field="state")
        if power is not None and ((kind in SINKS and power > 0) or (kind == "obc" and power < 0)):
            raise InputValidationError("Power sign conflicts with this unidirectional HV port", field="power_W")
        schedule.append((when, state, power))
    return Port(d["id"], kind, basis.strip(), _num(d.get("current_limit_A"), "current_limit_A", low=0),
                _num(d.get("valid_until_ms"), "valid_until_ms", low=0), tuple(schedule), d.get("controllable"),
                _num(d.get("shaft_speed_rpm"), "shaft_speed_rpm"),
                _num(d.get("regen_efficiency"), "regen_efficiency", positive=True, high=1),
                _num(d.get("passive_regen_W"), "passive_regen_W", low=0),
                d.get("must_deliver", False), _num(d.get("resistance_ohm"), "resistance_ohm", positive=True),
                _num(d.get("available_absorb_W"), "available_absorb_W", low=0))


def _candidate(row, ports):
    _fields(row, ("name", "capacitance_uF", "trip_V", "delay_ms", "regen_fraction", "obc_fraction",
                  "regen_torque_limit_Nm", "sink_port", "sink_power_W"), "candidate")
    c = {"name": row["name"], "capacitance_uF": _num(row.get("capacitance_uF"), "capacitance_uF", positive=True),
         "trip_V": _num(row.get("trip_V"), "trip_V", positive=True),
         "delay_ms": _num(row.get("delay_ms"), "delay_ms", low=0),
         "regen_fraction": _num(row.get("regen_fraction", 1), "regen_fraction", low=0, high=1),
         "obc_fraction": _num(row.get("obc_fraction", 1), "obc_fraction", low=0, high=1),
         "regen_torque_limit_Nm": _num(row.get("regen_torque_limit_Nm"), "regen_torque_limit_Nm", low=0),
         "sink_port": row.get("sink_port"), "sink_power_W": _num(row.get("sink_power_W"), "sink_power_W", low=0)}
    if any(c[k] is None for k in ("regen_fraction", "obc_fraction")):
        raise InputValidationError("Response fractions must be finite", field="candidate")
    if (c["sink_power_W"] is None) != (c["sink_port"] is None):
        raise InputValidationError("Declare both controlled sink id and power", field="sink_port")
    if c["sink_port"] is not None and (not isinstance(c["sink_port"], str) or
                                       c["sink_port"] not in {p.id for p in ports if p.kind in ("battery", "dump", "lv")}):
        raise InputValidationError("Use a declared battery, HV-LV load or dump path", field="sink_port")
    action = c["regen_fraction"] < 1 or c["obc_fraction"] < 1 or c["regen_torque_limit_Nm"] is not None or c["sink_port"]
    if not action and c["delay_ms"] is None:
        c["delay_ms"] = 0.
    if (action or c["delay_ms"]) and c["trip_V"] is None:
        raise InputValidationError("A delayed or triggered intervention needs its voltage threshold", field="trip_V")
    if c["regen_torque_limit_Nm"] is not None and sum(p.kind == "traction" for p in ports) != 1:
        raise InputValidationError("A shaft torque limit needs a single identified traction port", field="regen_torque_limit_Nm")
    return c


def _plan(mode, ports, states, c, corner, acted):
    original, command, ceilings, resistors, passive_power = [], [], [], [], []
    blocked = []
    for p in ports:
        state, req = states.get(p.id, ("unknown", None))
        if not p.basis or state == "unknown" or (req is None and state not in OFF):
            return None, f"{p.id}의 단자 전력·경로 상태·출처가 확인되지 않았습니다."
        req = req or 0.
        if p.kind == "traction" and req > 0:
            req *= corner["regen_factor"]
            if not math.isfinite(req):
                return None, f"{p.id}의 회생 전력과 편차 배수의 곱이 수치 범위를 넘습니다."
        if state not in OFF and req and ((mode == "driving" and p.kind == "obc") or
                                         (mode == "parked_charging" and p.kind == "traction")):
            return None, f"{p.id}의 활성 전력은 선택한 {mode} 모드의 연결 범위를 벗어납니다."
        setpoint = req
        passive = 0.
        fraction = c["regen_fraction"] if p.kind == "traction" else c["obc_fraction"] if p.kind == "obc" else 1.
        torque = c["regen_torque_limit_Nm"] if p.kind == "traction" else None
        derate = req > 0 and (fraction < 1 or torque is not None)
        sink = c["sink_port"] == p.id
        if acted and (derate or sink):
            if state in OFF or p.controllable is False:
                blocked.append(p.id)
            elif p.controllable is not True:
                return None, f"{p.id}의 제어 가능 근거가 없어 반응 이후의 전력을 결정할 수 없습니다."
            elif sink:
                if p.kind in {"battery", "lv"} and c["sink_power_W"] > max(0., -req) and p.available_absorb is None:
                    return None, f"{p.id}의 추가 흡수에 필요한 배터리 충전 수용력 또는 실제 LV 부하의 HV 환산 전력이 없습니다."
                setpoint = min(req, -c["sink_power_W"])
            else:
                setpoint = req * fraction
                if p.kind == "traction" and p.passive is None:
                    return None, f"{p.id} 토크 제한 후 비제어 정류 등 잔류 DC 회생 전력을 확인하세요."
                if torque is not None:
                    if p.rpm is None or p.efficiency is None:
                        return None, f"{p.id} 축 토크 제한에서 HV 전력으로 변환할 속도·효율이 없습니다."
                    cap_W = torque * abs(p.rpm) * (2 * math.pi / 60) * p.efficiency
                    setpoint = min(setpoint, cap_W)
                if p.kind == "traction":
                    passive = p.passive
        if p.available_absorb is not None:
            setpoint = max(setpoint, -p.available_absorb)
        if state in OFF:
            setpoint = 0.
            # Gate disable is not galvanic isolation. The declared residual DC
            # power already crosses the HV interface and bypasses PWM current control.
            if state == "disabled" and p.kind == "traction" and mode == "driving":
                if p.passive is None:
                    return None, f"{p.id} 게이트 차단 후 실제 단자 회생 전력 또는 물리적 절연 근거가 없습니다."
                passive = p.passive
            elif state == "disabled" and p.kind == "traction" and p.passive:
                return None, f"{p.id}의 잔류 회생 전력은 정차 모드의 무회전 경계와 맞지 않습니다."
        if (setpoint or passive) and p.amps is None:
            return None, f"{p.id}의 실제 단자 전류 제한을 확인하세요."
        original.append(req)
        command.append(setpoint)
        ceilings.append(p.amps or 0.)
        passive_power.append(passive)
        resistors.append(0. if p.resistance is None else 1. / p.resistance)
    return _Power(np.array(original), np.array(command), np.array(ceilings), np.array(resistors),
                  np.array(passive_power), blocked), None


@dataclass
class _Power:
    request: np.ndarray
    command: np.ndarray
    amps: np.ndarray
    conductance: np.ndarray
    passive: np.ndarray
    blocked: list

    def at(self, voltage):
        """Port-by-voltage array. A dump branch may additionally be resistor-limited."""
        v = np.atleast_1d(voltage)
        bound = np.minimum(np.abs(self.command)[:, None], self.amps[:, None] * v)
        resistor = self.conductance > 0
        if np.any(resistor):
            bound[resistor] = np.minimum(bound[resistor], self.conductance[resistor, None] * v**2)
        actual = np.sign(self.command)[:, None] * bound
        bypass = self.passive > 0
        if np.any(bypass):
            actual[bypass] = np.maximum(actual[bypass], self.passive[bypass, None])
        return actual


def _surface(voltage, direction):
    def event(_t, y):
        return y[0] - voltage
    event.direction = direction
    event.terminal = True
    return event


def _segment(start, end, v0, C, domain, trip, power):
    """Autonomous scalar flow between commands. Its extrema lie at segment endpoints.

    Integrate voltage, then independently quadrature each port's watts along dense
    output. Split at current / resistor saturation and at every solver step.
    """
    flow = float(power.at(v0).sum())
    trigger = None
    if flow == 0.:
        times = [start, end]
        def voltage(t):
            return np.full_like(np.asarray(t, dtype=float), v0)
    else:
        direction = 1 if flow > 0 else -1
        events = [_surface(domain[1] if direction == 1 else domain[0], direction)]
        if trip is not None and direction == 1 and trip > v0:
            events.append(_surface(trip, 1))
        evaluations = 0
        def derivative(_t, y):
            nonlocal evaluations
            evaluations += 1
            if evaluations % 256 == 0:
                monitor.step()
            if evaluations > 20000:
                raise ArithmeticError("유효 전압 구간에서 적분이 수렴하지 않았습니다. 시간·전력·C 단위를 확인하세요.")
            # Root location may query a trial step beyond the validity boundary.
            v = max(float(y[0]), domain[0] * .5)
            return [float(power.at(v).sum()) * .001 / (C * v)]  # time coordinate in ms
        with progress.span(1 + 20000 // 256, "포트 조건 전압 적분") as monitor:
            monitor.step()
            sol = solve_ivp(derivative, (start, end), [v0], method="DOP853", rtol=2e-10, atol=1e-9,
                            dense_output=True, events=events)
        if not sol.success:
            raise ArithmeticError("전압 적분이 수렴하지 않았습니다.")
        def voltage(t):
            return sol.sol(t)[0]
        times = list(sol.t)
        end = times[-1]
        if len(sol.t_events[0]):
            trigger = "domain_exit"
        elif len(events) == 2 and len(sol.t_events[1]):
            trigger = "threshold"
    v1 = float(voltage(end))
    def crossing(level):
        if level == v0:
            return start
        if level == v1:
            return end
        if min(v0, v1) < level < max(v0, v1):
            return brentq(lambda t: float(voltage(t)) - level, start, end, xtol=1e-12)
        return None
    for demand, request, amps, conductance, passive in zip(abs(power.command), abs(power.request), power.amps,
                                                           power.conductance, power.passive):
        if not demand:
            continue
        levels = [demand / amps] if amps else []
        if amps and 0 < request < demand:
            levels.append(request / amps)
        if amps and 0 < passive < demand:
            levels.append(passive / amps)
        if conductance:
            levels.extend((math.sqrt(demand / conductance), amps / conductance))
            if 0 < request < demand:
                levels.append(math.sqrt(request / conductance))
        for level in levels:
            t = crossing(level)
            if t is not None:
                times.append(t)
    times = np.array(sorted(set(times)))
    low, high = times[:-1], times[1:]
    half, mid = .5 * (high - low), .5 * (high + low)
    def integrate(nodes, weights):
        if not half.size:
            zero = np.zeros(len(power.command))
            return zero, zero
        t = (mid[:, None] + half[:, None] * nodes).ravel()
        w = (half[:, None] * weights).ravel() * .001
        actual = power.at(voltage(t))
        demand = power.request[:, None]
        same_direction = np.maximum(0., np.sign(demand) * actual)
        missed = np.maximum(0., abs(demand) - same_direction)
        return actual @ w, missed @ w
    energy, shortfall = integrate(NODES, WEIGHTS)
    low_energy, low_shortfall = integrate(LOW_NODES, LOW_WEIGHTS)
    quadrature_difference = max(float(np.abs(energy - low_energy).sum()), float(np.abs(shortfall - low_shortfall).sum()))
    residual = float(energy.sum()) - .5 * C * (v1 - v0) * (v1 + v0)
    tolerance = max(1e-8, 2e-8 * (.5 * C * max(v0, v1)**2 + float(np.abs(energy).sum())))
    if not all(map(math.isfinite, (residual, tolerance, quadrature_difference))) or max(abs(residual), quadrature_difference) > tolerance:
        raise ArithmeticError(f"포트 에너지 독립 적분 검산 범위 초과 ({residual:.5g} J, {quadrature_difference:.5g} J).")
    # Inside a saturation cell, the current magnitude is constant, proportional to V, or inversely proportional to V.
    volts = np.asarray(voltage(times))
    currents = np.max(np.abs(power.at(volts)) / volts, axis=1)
    limited = np.zeros_like(energy)
    if mid.size:
        limited = (np.abs(power.at(voltage(mid))) < abs(power.command)[:, None] * (1 - 1e-12)) @ (2 * half)
    return end, v1, voltage, crossing, energy, shortfall, currents, limited, residual, tolerance, quadrature_difference, trigger


def _run(b, ports, candidate, corner, base_C):
    C_uF = candidate["capacitance_uF"] if candidate["capacitance_uF"] is not None else base_C
    effective_uF = C_uF * corner["capacitance_factor"] if C_uF is not None else None
    C = effective_uF * 1e-6 if effective_uF and math.isfinite(effective_uF) else None
    v = b["initial_V"]
    now = 0.
    peak = lowest = v
    energy = np.zeros(len(ports))
    currents, limited = energy.copy(), energy.copy()
    shortfall = energy.copy()
    asks, delivered = 0., 0.
    trace, events, issues, failures = [], [], [], []
    coverage_end = b["horizon_ms"]
    for p in ports:
        coverage_end = min(coverage_end, p.until if p.until is not None else 0.)
    changes = {0.: []}
    for p in ports:
        for stamp, state, demand in p.schedule:
            if stamp <= coverage_end:
                changes.setdefault(stamp, []).append((p, state, demand))
    cuts = sorted({*changes, coverage_end})
    states = {}
    detect = action = pending = first_limit = None
    residual = quadrature_delta = audit_budget = 0.
    near_boundary = False
    blocked = set()
    boundary_reasons = set()
    def event(t, kind, detail):
        events.append({"t_ms": float(t), "event": kind, "detail": detail})
    def record(t, voltage, watts, side):
        trace.append({"t_ms": float(t), "V": float(voltage), "net_W": float(watts.sum()),
                      "port_W": {p.id: float(value) for p, value in zip(ports, watts)}, "side": side})
    def observe(kind, t):
        nonlocal first_limit
        if kind not in boundary_reasons:
            boundary_reasons.add(kind)
            failures.append("HV 전압 상한 초과" if kind == "overvoltage" else "HV 전압 하한 미달")
            first_limit = float(t) if first_limit is None else min(first_limit, float(t))
            event(t, kind, failures[-1])
    def detect_at(t):
        nonlocal detect, pending
        detect = t
        event(t, "threshold", f"HV ≥ {candidate['trip_V']:g} V")
        if candidate["delay_ms"] is None:
            if t < b["horizon_ms"]:
                issues.append("검출 후 실제 반응 지연이 없어 이후 단자 전력을 정할 수 없습니다. 확인한 지연을 입력하세요.")
        else:
            pending = t + candidate["delay_ms"] + corner["delay_add_ms"]
    if not b.get("basis", "").strip():
        issues.append("초기조건과 전압 허용범위의 출처를 입력하세요.")
    if C is None or C <= 0 or not math.isfinite(C):
        issues.append("해당 설계의 유효 DC 링크 정전용량이 필요합니다.")
        C = None
    largest_voltage = max(v, b["max_V"], b["valid_voltage_V"][1])
    if C and not math.isfinite(C * (largest_voltage * largest_voltage)):
        issues.append("정전용량과 전압으로 정한 에너지 범위를 수치로 표현할 수 없습니다.")
        C = None
    if not b["valid_voltage_V"][0] <= v <= b["valid_voltage_V"][1]:
        issues.append("초기 전압이 모델 적용 영역 밖입니다.")
    if not ports:
        issues.append("연결·절연 상태를 확인한 전력 포트가 없습니다.")
    if b.get("basis", "").strip():
        if v > b["max_V"]:
            observe("overvoltage", 0.)
        elif v < b["min_V"]:
            observe("undervoltage", 0.)
    schedule_index = 0
    while now < coverage_end and not issues:
        if cuts[schedule_index] == now:
            for p, state, demand in changes.get(now, []):
                states[p.id] = (state, demand)
                event(now, "schedule", f"{p.id} · {state} · {demand} W")
            schedule_index += 1
        trip = candidate["trip_V"]
        if detect is None and trip is not None and v >= trip:
            detect_at(now)
            if issues:
                break
        if pending is not None and pending == now:
            action, pending = now, None
            event(now, "action", "보호 제어 명령 적용")
        power, missing = _plan(b["mode"], ports, states, candidate, corner, action is not None)
        if missing:
            issues.append(missing)
            break
        for pid in power.blocked:
            if pid not in blocked:
                event(now, "action_blocked", f"{pid} 제어/도통 경로 사용 불가")
                blocked.add(pid)
        end = cuts[schedule_index]
        if pending is not None:
            end = min(end, pending)
        try:
            with np.errstate(over="raise", divide="raise", invalid="raise"):
                record(now, v, power.at(v)[:, 0], "after")
                span = _segment(now, end, v, C, b["valid_voltage_V"], trip if detect is None else None, power)
        except (ArithmeticError, ValueError, RuntimeError) as exc:
            issues.append(f"수치 검산 중단. {exc}")
            break
        stop, next_v, voltage, crossing, joules, lost, amps, capped, err, tol, quad_err, stop_kind = span
        duration = stop - now
        peak, lowest = max(peak, next_v), min(lowest, next_v)
        energy += joules
        currents = np.maximum(currents, amps)
        limited += capped
        residual += err
        audit_budget += tol
        quadrature_delta += quad_err
        wanted = abs(power.request) * (duration * .001)
        shortfall += lost
        regen = np.array([p.kind == "traction" and w > 0 for p, w in zip(ports, power.request)])
        asks += float(wanted[regen].sum())
        # A later surplus cannot make up earlier missed braking service.
        delivered += float((wanted[regen] - lost[regen]).sum())
        samples = list(np.linspace(now, stop, max(2, 1 + math.ceil(100 * (duration / b["horizon_ms"])))))
        vtol = 2e-8 * max(v, next_v, 1.)
        for what, bound, clearance in (("overvoltage", b["max_V"], b["max_V"] - max(v, next_v)),
                                       ("undervoltage", b["min_V"], min(v, next_v) - b["min_V"])):
            cross = crossing(bound)
            if cross is not None:
                samples.append(cross)
            if clearance < -vtol:
                observe(what, now if cross is None else cross)
            elif abs(clearance) <= vtol and next_v != v and not (v == bound and abs(next_v-bound) > vtol):
                near_boundary = True
        for t in sorted(set(samples) - {now}):
            val = float(voltage(t))
            record(t, val, power.at(val)[:, 0], "before" if t == stop else "inside")
        # The validity interval is closed; reaching its surface at an external change
        # is allowed. Re-evaluate the next power law before extrapolating past it.
        time_roundoff = 32 * math.ulp(float(end))
        at_scheduled_end = duration > 0 and abs(stop - end) <= time_roundoff
        now, v = float(end if at_scheduled_end else stop), next_v
        if stop_kind == "domain_exit" and not at_scheduled_end:
            event(now, "domain_exit", "선언한 포트 모델 전압 범위에 도달")
            issues.append("전압 모델 적용 영역을 벗어나는 이후 구간은 관측되지 않았습니다.")
            break
        if stop_kind == "threshold":
            detect_at(now)
        if duration == 0 and stop_kind is None:
            issues.append("시간 적분이 진행되지 않았습니다.")
            break
    if coverage_end < b["horizon_ms"] and now >= coverage_end:
        issues.append("포트 스케줄의 근거 시간이 평가 종료 전에 끝납니다.")
        event(coverage_end, "coverage_end", ", ".join(p.id for p in ports if p.until is None or p.until == coverage_end))
    if near_boundary:
        issues.append("경계와 예측 전압의 차이가 수치 해상도 안에 있습니다.")
    if now == b["horizon_ms"] and not issues:
        # Exogenous schedules are right-continuous. An unknown post-event power exactly at the end
        # cannot alter stored capacitor energy at this instant, but must not be used beyond it.
        if pending == now:
            action = now
            event(now, "action", "평가 끝 시각 보호 명령 · 이후 효과 미관측")
    for i, p in enumerate(ports):
        if p.amps is not None and currents[i] > p.amps + 2e-8 * max(1., p.amps):
            failures.append(f"{p.id} 단자 전류 한계 초과 ({currents[i]:.6g} A > {p.amps:g} A)")
        if p.must_deliver and shortfall[i] > 64 * math.ulp(max(abs(energy[i]), shortfall[i])):
            if shortfall[i] > audit_budget:
                failures.append(f"{p.id} 필수 전달 전력 미달 ({shortfall[i]:.5g} J)")
            else:
                issues.append(f"{p.id} 필수 전달 전력 여유가 수치 해상도 이내입니다.")
    fraction = delivered / asks if asks > 0 else None
    retention = b.get("min_regen_fraction")
    if retention is not None:
        if fraction is None:
            issues.append("회생 전력 유지율을 확인할 양의 회생 요구 구간이 없습니다.")
        elif now == b["horizon_ms"]:
            gap = retention * asks - delivered
            if gap > audit_budget:
                failures.append("고객 회생 전력 전달 비율 미달")
            elif gap > 64 * math.ulp(asks):
                issues.append("회생 전달 비율과 요구값의 차이가 수치 해상도 이내입니다.")
    complete = now == b["horizon_ms"] and not issues
    status = "FAIL" if failures else "PASS" if complete else "UNKNOWN"
    reason = " · ".join(dict.fromkeys([*failures, *issues])) or "전체 지정 구간에서 전압·필수 전달 조건 충족"
    observed = now > 0
    return {"corner": corner["name"], "status": status, "reason": reason, "complete": complete,
            "observed_until_ms": now, "capacitance_uF": effective_uF if C else None,
            "initial_V": b["initial_V"], "peak_V": peak, "min_V": lowest, "end_V": v,
            "limit_crossing_ms": first_limit, "detect_ms": detect, "action_ms": action,
            "available_headroom_J": .5*C*(b["max_V"]**2 - b["initial_V"]**2) if C else None,
            "capacitor_delta_J": .5*C*(v - b["initial_V"])*(v + b["initial_V"]) if C and observed else None,
            "net_port_energy_J": float(energy.sum()) if observed else None,
            "residual_J": residual if observed else None, "audit_tolerance_J": audit_budget if observed else None,
            "quadrature_difference_J": quadrature_delta if observed else None,
            "regen_requested_J": asks if observed else None, "regen_delivered_J": delivered if observed else None,
            "unserved_regen_J": max(0., asks - delivered) if observed else None, "regen_retained_fraction": fraction,
            "ports": [{"id": p.id, "kind": p.kind, "energy_J": float(energy[i]) if observed else None,
                       "peak_current_A": float(currents[i]) if observed else None, "current_limit_A": p.amps,
                       "limited_ms": float(limited[i]) if observed else None,
                       "unserved_J": float(shortfall[i]) if observed else None, "basis": p.basis}
                      for i, p in enumerate(ports)], "trace": trace, "events": sorted(events, key=lambda e: e["t_ms"])}


def sections(body):
    """Only use the project's capacitor when no effective value is provided for that candidate."""
    if not isinstance(body, dict) or body.get("capacitance_uF") is not None:
        return ()
    candidates = body.get("candidates")
    if isinstance(candidates, list) and any(isinstance(c, dict) and c.get("capacitance_uF") is None for c in candidates):
        return ("dc_link",)
    return ()


def evaluate(body, project=None):
    """Compare candidate interventions for one witnessed topology and the listed discrete uncertainty cases."""
    b = dict(_fields(body, ("mode", "basis", "initial_V", "min_V", "max_V", "valid_voltage_V", "capacitance_uF",
                            "horizon_ms", "ports", "candidates", "corners", "min_regen_fraction"), "bus_energy"))
    if not isinstance(b.get("mode"), str) or b["mode"] not in MODES:
        raise InputValidationError("Choose driving or parked_charging", field="mode")
    if not isinstance(b.get("basis", ""), str):
        raise InputValidationError("Provide a source reference", field="basis")
    for key in ("initial_V", "min_V", "max_V", "horizon_ms"):
        b[key] = _num(b.get(key), key, positive=True)
        if b[key] is None:
            return {"status": "INPUT_REQUIRED", "summary": "초기조건·평가창을 지정하세요.", "next_action": key,
                    "candidates": [], "scope": {"mode": b["mode"]}}
    if b["min_V"] >= b["max_V"]:
        raise InputValidationError("Minimum must be below the maximum", field="min_V")
    if b.get("valid_voltage_V") is None:
        return {"status": "INPUT_REQUIRED", "summary": "전력 포트 모델의 유효 전압 범위가 필요합니다.",
                "next_action": "valid_voltage_V", "candidates": [], "scope": {"mode": b["mode"]}}
    if not isinstance(b["valid_voltage_V"], (list, tuple)):
        raise InputValidationError("Supply the lower and upper port-model voltages", field="valid_voltage_V")
    lo, hi = interval("valid_voltage_V", b["valid_voltage_V"])
    if lo <= 0 or lo >= hi:
        raise InputValidationError("Provide a positive, nonempty validity interval", field="valid_voltage_V")
    b["valid_voltage_V"] = [lo, hi]
    b["min_regen_fraction"] = _num(b.get("min_regen_fraction"), "min_regen_fraction", low=0, high=1)
    raw_ports = b.get("ports", [])
    if not isinstance(raw_ports, list):
        raise InputValidationError("Provide a list of HV ports", field="ports")
    ports = [_port(p) for p in (_records(raw_ports, "ports", "id") if raw_ports else [])]
    if not b.get("candidates"):
        return {"status": "INPUT_REQUIRED", "summary": "비교할 링크 설계가 없습니다.", "next_action": "candidates",
                "candidates": [], "scope": {"mode": b["mode"]}}
    candidates = [_candidate(row, ports) for row in _records(b["candidates"], "candidates", "name")]
    corners = []
    for raw in _records(b.get("corners", [{"name": "명목"}]), "corners", "name"):
        _fields(raw, ("name", "capacitance_factor", "regen_factor", "delay_add_ms"), "corner")
        corner = {"name": raw["name"], "capacitance_factor": _num(raw.get("capacitance_factor", 1), "capacitance_factor", positive=True),
                  "regen_factor": _num(raw.get("regen_factor", 1), "regen_factor", low=0),
                  "delay_add_ms": _num(raw.get("delay_add_ms", 0), "delay_add_ms", low=0)}
        if any(v is None for v in corner.values()):
            raise InputValidationError("An uncertainty case needs finite parameter values", field="corners")
        corners.append(corner)
    if len(candidates)*len(corners) > 256 or sum(len(p.schedule) for p in ports) > 2000:
        raise InputValidationError("Split this campaign into smaller operating windows or candidate sets", field="candidates")
    source = None
    c_nom = _num(b.get("capacitance_uF"), "capacitance_uF", positive=True)
    if sections(b) and project is not None and project.has("dc_link"):
        c_nom = _num(project.data("dc_link").get("C_uF"), "dc_link.C_uF", positive=True)
        source = project.identity(["dc_link"])
    condition = {k: b[k] for k in ("mode", "initial_V", "min_V", "max_V", "valid_voltage_V",
                                    "horizon_ms", "min_regen_fraction")}
    condition.update(basis=b.get("basis", ""), ports=raw_ports)
    outputs = []
    with progress.span(len(candidates)*len(corners), "DC link energy") as span:
        for c in candidates:
            runs = []
            for corner in corners:
                span.step(f"{c['name']} · {corner['name']}")
                run = _run(b, ports, c, corner, c_nom)
                run["condition_sha256"] = content_sha256({**condition, "corner": corner})
                runs.append(run)
            states = {r["status"] for r in runs}
            status = "FAIL" if "FAIL" in states else "PASS" if states == {"PASS"} else "UNKNOWN"
            outputs.append({"name": c["name"], "status": status, "design": c, "runs": runs})
    passing = [r["name"] for r in outputs if r["status"] == "PASS"]
    status = "PASS" if passing else "FAIL" if all(r["status"] == "FAIL" for r in outputs) else "UNKNOWN"
    summary = (f"지정한 {len(corners)}개 조건을 모두 충족한 후보 {len(passing)}개 / 전체 {len(outputs)}개. "
               f"기준 후보 {outputs[0]['name']} {outputs[0]['status']}.")
    next_action = ("전압 여유와 미전달 회생 에너지를 비교한 뒤 선택한 후보의 차단 시각·실제 HV 포트 전력을 계측하세요."
                   if passing else "제약 위반과 미관측 시간 및 포트를 확인하고 용량·반응 지연·가용 흡수 경로를 재시험하세요.")
    scope = {k: b[k] for k in ("mode", "initial_V", "min_V", "max_V", "horizon_ms", "valid_voltage_V", "min_regen_fraction")}
    scope.update(basis=b.get("basis", ""), listed_corners=[c["name"] for c in corners], corners=corners,
                 power_sign="공통 HV 노드 유입 +, 유출 −", scope="명시한 시간창과 개별 불확실성 조건의 모델 계산",
                 continuous_region="NOT_ESTABLISHED", project=source, evidence_level="model_calculation",
                 port_ids=[p.id for p in ports], condition_sha256=content_sha256(condition),
                 assumptions=["지정한 포트 목록이 이 시험의 공통 HV 경계를 완전히 기술한다고 가정합니다.",
                              "포트 요구 전력과 실제 단자 전력은 다를 수 있습니다. 배터리·LV는 추가 흡수 가능한 HV 전력이 확인된 범위에서만 제어됩니다.",
                              "규정한 HV 단자 전력과 실제 제어 가능한 전류 제한기를 사용합니다. 배터리 직결 회로에는 소스 임피던스 모델이 필요합니다.",
                              "정전용량은 각 시험에서 일정하며 초기 전압은 지정한 측정 경계의 값입니다.",
                              "회생 제한은 지정한 축속도·효율과 잔류 DC 회생 전력을 사용합니다. 이 잔류 전력은 PWM 제어가 차단할 수 없는 해당 시험 범위의 HV 단자 모델값입니다.",
                              "시간창에서 계산한 흡수 에너지와 포트 전류는 초퍼 펄스 정격·온도 상승 검토에 사용할 수 있습니다.",
                              "차단 아크·배선 인덕턴스·반도체 리플·무제어 정류 파형은 별도 계측이나 회로 모델이 필요합니다."])
    return {"status": status, "summary": summary, "next_action": next_action, "scope": scope,
            "input_sha256": content_sha256(body), "passing_candidates": passing, "candidates": outputs}
