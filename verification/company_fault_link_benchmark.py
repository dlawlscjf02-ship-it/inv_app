"""Time the built-in Python fault solver for three named synthetic cases, excluding UI and file I/O."""
import json
import platform
import statistics
from time import perf_counter

from traction_workbench import api
from traction_workbench.extensions.faultsim.study import scenario
from traction_workbench.project import builtin_project


def main():
    project = builtin_project()
    results = []
    for key in ("ov_regen", "ov_slow", "cs_offset"):
        case = scenario(key)
        api.fault_sim(case, project)
        seconds = []
        for _ in range(5):
            start = perf_counter()
            run = api.fault_sim(case, project)
            seconds.append(perf_counter() - start)
        results.append({"case": key, "status": run["status"], "horizon_ms": case["horizon_ms"],
                        "samples": len(run["trace"]["t"]), "wall_s": seconds,
                        "median_s": statistics.median(seconds), "peak_vdc_V": run["metrics"]["v_dc_max_V"],
                        "first_detection_ms": run["metrics"]["first_detection_ms"]})
    print(json.dumps({"origin": "SYNTHETIC_FIXTURE", "runtime": platform.python_version(), "os": platform.system(),
                      "machine": platform.machine(), "target_model": "NOT_RUN", "cases": results}, indent=2))


if __name__ == "__main__":
    main()
