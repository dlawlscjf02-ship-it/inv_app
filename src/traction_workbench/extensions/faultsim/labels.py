"""How the causal simulation names reactions, faults, quantities and parameters in the texts people read (events,
verdict details, scope statements).  The results keep the codes in their own fields; only the prose uses these."""

from __future__ import annotations

REACTION_LABELS = {"safe_state": "safe state (policy)", "asc_low": "ASC-low", "asc_high": "ASC-high",
                   "six_switch_off": "6SO", "torque_zero": "zero torque", "report_only": "report only", "pwm": "PWM",
                   "off": "gates off", "torque_ramp": "torque ramp to zero",
                   "current_to_asc": "current pre-conditioning to the ASC point", "voltage_ramp": "voltage ramp to zero",
                   "sequential_asc_low": "phase-sequential ASC-low", "sequential_asc_high": "phase-sequential ASC-high",
                   "seq_asc_low": "phase-sequential ASC-low", "seq_asc_high": "phase-sequential ASC-high",
                   "vdc_hysteresis_low": "Vdc hysteresis 6SO / ASC-low",
                   "vdc_hysteresis_high": "Vdc hysteresis 6SO / ASC-high"}
# fault kinds: description and parameters (name, kind, choices / default) - the UI builds its editors from this
FAULT_KINDS = {
    "sensor": ("a sensor's reading (offset / gain / stuck / stuck_last / lost / delay)",
               (("target", "sensor", None), ("mode", ("offset", "gain", "stuck", "stuck_last", "lost", "delay"),
                                              "offset"), ("value", "float", 0.0))),
    "torque_command": ("the torque command message (stale / value / offset / sign_flip / loss) on the control's "
                       "message, the monitor's copy or both (a common source, e.g. the sender)",
                       (("mode", ("stale", "value", "offset", "sign_flip", "loss"), "value"), ("value", "float", 0.0),
                        ("paths", ("control", "monitor", "both"), "control"))),
    "control_task_stop": ("the control task stops (the PWM unit keeps its last compare values)", ()),
    "mcu_reset": ("the MCU resets (PWM outputs take their reset state; software halted until booted)",
                  (("duration_s", "float", 0.005),)),
    "pwm_output": ("one leg's PWM output fails (stuck duty / off / upper_on / lower_on)",
                   (("leg", ("a", "b", "c"), "a"), ("mode", ("stuck_duty", "off", "upper_on", "lower_on"), "off"),
                    ("value", "float", 0.5))),
    "switch_open": ("a power switch fails open", (("leg", ("a", "b", "c"), "a"), ("device", ("upper", "lower"), "upper"))),
    "switch_short": ("a power switch fails short", (("leg", ("a", "b", "c"), "a"),
                                                   ("device", ("upper", "lower"), "upper"))),
    "diode_open": ("a freewheeling diode fails open", (("leg", ("a", "b", "c"), "a"),
                                                      ("device", ("upper", "lower"), "upper"))),
    "phase_open": ("a motor phase connection opens", (("phase", ("a", "b", "c"), "a"),)),
    "gate_supply_loss": ("the gate-driver supply of one side is lost (resource GATE_UPPER / GATE_LOWER)",
                         (("side", ("upper", "lower", "both"), "lower"),)),
    "battery_disconnect": ("the main contactor opens", ()),
    "contactor_stuck": ("the main contactor does not open when commanded (welded)", ()),
    "charge_acceptance_loss": ("the battery stops accepting charge: the BMS charge-current limit drops",
                               (("limit_A", "float", 0.0),)),
    "mechanism_disabled": ("a safety mechanism is silently inactive (latent fault)", (("mechanism", "mechanism", None),)),
    "path_lost": ("a reaction path cannot actuate (latent fault)", (("path", "path", None),)),
    "resource_loss": ("a shared resource is lost (every sensor, mechanism and path that needs it)",
                      (("resource", "resource", None),)),
}


FAULT_LABELS = {"sensor": "sensor fault", "torque_command": "torque command fault",
                "control_task_stop": "control task stop", "mcu_reset": "MCU reset", "pwm_output": "PWM output fault",
                "switch_open": "switch open", "switch_short": "switch short", "diode_open": "diode open",
                "phase_open": "phase open", "gate_supply_loss": "gate supply loss",
                "battery_disconnect": "battery disconnect", "contactor_stuck": "contactor welded",
                "charge_acceptance_loss": "loss of charge acceptance", "mechanism_disabled": "latent mechanism fault",
                "path_lost": "latent reaction-path loss", "resource_loss": "shared resource loss"}
QUANTITY_LABELS = {"v_dc": "V_dc", "i_phase_abs": "|i_phase| (largest of the three phases)",
                   "i_bat_charge": "battery charging current", "torque": "shaft torque", "torque_abs": "|shaft torque|",
                   "speed": "speed", "bridge_in": "bridge state", "i_d": "d-axis current i_d",
                   "torque_brake": "braking torque (opposing the rotation)"}
PARAM_LABELS = {"duration_s": "duration [s]", "duration_ms": "duration [ms]", "limit_A": "limit [A]",
                "threshold_A": "threshold [A]", "threshold_V": "threshold [V]", "debounce_ms": "debounce [ms]",
                "delay_us": "delay [us]", "filter_us": "filter [us]", "timeout_ms": "timeout [ms]"}
VALUE_LABELS = {**REACTION_LABELS, "upper_on": "upper switch on", "lower_on": "lower switch on",
                "stuck_duty": "stuck duty", "stuck_last": "stuck at the last value", "sign_flip": "sign flip"}


EXIT_LABELS = {"none": "holds", "time": "time", "done": "done", "i_below": "measured |i| below",
               "speed_below": "measured speed below", "vdc_below": "measured Vdc below",
               "vdc_above": "measured Vdc above"}


def reaction_label(r) -> str:
    return REACTION_LABELS.get(r, str(r))


def exit_label(e) -> str:
    return EXIT_LABELS.get(e, str(e).replace("_", " "))


def fault_label(kind) -> str:
    return FAULT_LABELS.get(kind, str(kind).replace("_", " "))


def quantity_label(q) -> str:
    return QUANTITY_LABELS.get(q, str(q))


def param_label(k) -> str:
    return PARAM_LABELS.get(k, str(k).replace("_", " "))


def value_label(v) -> str:
    return VALUE_LABELS.get(v, v.replace("_", " ")) if isinstance(v, str) else str(v)


def params_text(params: dict | None, kind=None) -> str:
    """Use the editor's field order (and stable order for extra fields) in every saved description."""
    params = params or {}
    fields = FAULT_KINDS.get(kind, ("", ()))[1]
    keys = [key for key, *_ in fields if key in params]
    keys.extend(sorted(params.keys() - keys))
    return ", ".join(f"{param_label(key)}={value_label(params[key])}" for key in keys)


def fault_text(kind, params: dict | None = None) -> str:
    p = params_text(params, kind)
    return fault_label(kind) + (f" ({p})" if p else "")
