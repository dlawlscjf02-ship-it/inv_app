"""Pure-stdlib hand equations for the immutable preregistration, without importing product modules."""

from math import exp, expm1, hypot, isclose, pi, sqrt
from pathlib import Path
import argparse
import hashlib
import json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    raw = Path(__file__).with_name("pe_design_audit_protocol.json").read_bytes()
    d = json.loads(raw)
    rows = []

    def check(name, reported, reference):
        assert isclose(reported, reference, rel_tol=2e-14, abs_tol=1e-10), (
            name,
            reported,
            reference,
        )
        rows.append(
            {"quantity": name, "independent_value": reference, "sealed_value": reported}
        )

    for point in d["rfq"]["operating_rows"]:
        n, t = point["speed_rpm"], point["torque_Nm"]
        omega = n * 9 * 2 * pi / 60
        omega_e = 4 * omega
        shaft = t / 9 * (1 / 0.96 if n * t >= 0 else 0.94)
        iq = shaft / (1.5 * 4 * 0.105)
        R = 0.02
        L = 0.00022
        psi = 0.105
        a = R**2 + (omega_e * L) ** 2
        b = 2 * omega_e**2 * L * psi
        c = (
            (omega_e * L * iq) ** 2
            + (R * iq + omega_e * psi) ** 2
            - (0.95 * 600 / sqrt(3)) ** 2
        )
        direct = 0.0 if c <= 0 else (-b + sqrt(b * b - 4 * a * c)) / (2 * a)
        amps = hypot(direct, iq)
        pcu = 1.5 * R * amps**2
        pinv = 150 + 0.008 * amps**2
        for field, value in {
            "motor_shaft_Nm": shaft,
            "motor_rpm": n * 9,
            "id_A": direct,
            "iq_A": iq,
            "peak_A": amps,
            "copper_W": pcu,
            "inverter_loss_W": pinv,
            "dc_W": omega * shaft + pcu + pinv,
        }.items():
            check(point["id"] + "." + field, point[field], value)
        if point["id"] == "LAUNCH":
            for cooling, theta in [("C140", 0.14), ("C30", 0.03)]:
                check(
                    "single " + cooling,
                    point["winding_" + cooling + "_C"],
                    65 - theta * pcu * expm1(-30 / 20),
                )
                # Alternative to summing endpoints: directly resimulate each on/rest piece as a one-pole relaxation.
                rise = 0.0
                peak = 0.0
                for _ in range(6):
                    rise = theta * pcu + (rise - theta * pcu) * exp(-12 / 20)
                    peak = max(peak, rise)
                    rise *= exp(-5 / 20)
                check(
                    "repeated " + cooling,
                    d["rfq"]["repeated"]["expected_winding_C"][cooling],
                    65 + peak,
                )
            check(
                "single junction",
                point["junction_C"],
                65 - 0.04 * pinv * expm1(-30 / 4),
            )
    f = d["fault"]
    cap = f["C_uF"] * 1e-6
    room = cap * (f["limit_V"] ** 2 - f["initial_V"] ** 2) / 2
    check("capacitor energy margin J", f["allowable_energy_J"], room)
    check(
        "voltage crossing ms after contact",
        f["crossing_after_contact_open_ms"],
        1000 * room / f["regen_W"],
    )

    def v(j, c=cap):
        return sqrt(f["initial_V"] ** 2 + 2 * j / c)

    p = f["regen_W"]
    h = f["horizon_after_open_ms"] * 0.001
    for label, end in [
        ("no_mitigation_peak_V", v(p * h)),
        ("double_cap_peak_V", v(p * h, cap * 2)),
        ("injection_cut_after_1p5ms_peak_V", v(p * 0.0015)),
        ("20kW_absorption_after_1p5ms_peak_V", v(p * h - 20000 * (h - 0.0015))),
    ]:
        check(label, f[label], end)
    b = d["bench"]
    n = b["prototypes"] * len(b["exposures_per_candidate"])
    check(
        "full serial bench minutes",
        b["required_minutes"],
        b["preparation_once_min"]
        + b["change_specimen_once_min"]
        + n
        * (b["active_per_exposure_min"] + b["mandatory_rig_cooldown_per_exposure_min"]),
    )
    b = d["commercial"]
    check(
        "upper forecast EUR",
        b["all_won_in_period_upper_EUR"],
        b["confirmed_current_period"]
        + min(b["unawarded_opportunity_units"], b["current_year_calloff_cap_units"])
        * b["unit_price"],
    )
    payload = {
        "origin": "manufactured, no production calculation or external observation",
        "protocol_sha256": hashlib.sha256(raw).hexdigest(),
        "checks": rows,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    print(len(rows), "sealed values independently reproduced")


if __name__ == "__main__":
    main()
