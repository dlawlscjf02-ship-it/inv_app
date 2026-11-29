"""Compare the stored design mission against the original public solver entry points.

Usage: python verification/design_experiment_parity.py /path/to/original-checkout
The child processes load each checkout through its own src tree. Times cover one
12-point mission after a warm run. No optional capability curves are computed.
"""

import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import time


def old():
    from traction_workbench.analysis.source import TheveninSource, resolve_terminal_voltage
    from traction_workbench.analysis.variation import apply
    from traction_workbench.io import drive_from_dict
    from traction_workbench.project import builtin_project
    from traction_workbench.scenario import Scenario
    from traction_workbench.solvers.policy import PolicyEvaluator

    p = builtin_project()
    base, limits = drive_from_dict(p.data("drive")), p.dc_limits()
    rows = []
    for rating, resistance in ((600, .07), (650, .07), (600, .03)):
        for source_factor, copper_factor in ((1., 1.), (1.25, 1.1)):
            for n, torque in ((3000, 100), (12000, 150)):
                sc = Scenario("fixed", n, 600, limits)
                d, sc = apply(base, sc, "I_peak_max_A", rating)
                d, sc = apply(d, sc, "Rs_ohm", d.motor.Rs_ohm * copper_factor)
                src = TheveninSource(resistance * source_factor, "synthetic design comparison")
                ds = resolve_terminal_voltage(d, sc, src, torque)
                assert ds["status"] == "RESOLVED"
                v = ds["V_terminal_V"]
                sol = PolicyEvaluator(d, sc.with_(Vdc_V=v)).solve(torque)
                pt = sol.point
                loss = pt.Pcu_W + pt.Pinv_W + pt.Prot_W + src.R_eq_ohm * pt.Idc_A**2
                rows.append([sol.policy_claim.status.verdict, loss, v, pt.i_peak_A])
    return rows


def new():
    from traction_workbench.project import builtin_project
    from traction_workbench.studies.design_experiment import example_experiment, run_experiment

    p = builtin_project()
    result = run_experiment(p.data("drive"), p.limits_dict(), example_experiment())
    return [[row["verdict"], row["metrics"]["system_loss_W"], row["metrics"]["terminal_voltage_V"],
             row["metrics"]["current_peak_A"]] for c in result["candidates"] for row in c["points"]]


def worker(method):
    run = old if method == "old" else new
    out = run()
    wall, cpu = [], []
    for _ in range(7):
        t, c = time.perf_counter(), time.process_time()
        assert run() == out
        wall.append(time.perf_counter() - t)
        cpu.append(time.process_time() - c)
    from traction_workbench.identity import implementation
    return {"implementation": implementation(), "warm_median_wall_s": statistics.median(wall),
            "warm_median_cpu_s": statistics.median(cpu), "rows": out}


def main(original):
    script = Path(__file__).resolve()
    result = {"python": platform.python_version(), "platform": platform.platform(), "warm_repetitions": 7}
    for method, tree in (("old", Path(original).resolve()), ("new", script.parents[1])):
        env = {**os.environ, "PYTHONPATH": str(tree / "src"), "OPENBLAS_NUM_THREADS": "1"}
        child = subprocess.run([sys.executable, str(script), "--worker", method], cwd=tree, env=env,
                               stdout=subprocess.PIPE, check=True, text=True)
        result[method] = json.loads(child.stdout)
    before, after = result["old"].pop("rows"), result["new"].pop("rows")
    assert len(before) == len(after) == 12
    result["identical_verdicts"] = all(a[0] == b[0] for a, b in zip(before, after))
    result["max_abs_difference"] = {name: max(abs(a[i] - b[i]) for a, b in zip(before, after))
                                   for i, name in enumerate(("system_loss_W", "terminal_voltage_V", "phase_peak_A"), 1)}
    # Allow floating-point reordering when summing loss ports, checked on the watts scale.
    assert result["identical_verdicts"]
    assert result["max_abs_difference"]["system_loss_W"] <= 1e-8
    assert max(result["max_abs_difference"][k] for k in ("terminal_voltage_V", "phase_peak_A")) <= 1e-10
    return result


if __name__ == "__main__":
    print(json.dumps(worker(sys.argv[2]) if sys.argv[1] == "--worker" else main(sys.argv[1]), indent=2))
