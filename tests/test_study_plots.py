"""Rendered geometry, selected observations and CSV carry the same source values."""

import copy

import numpy as np
import pytest

pytest.importorskip("matplotlib")
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from traction_workbench.desktop.pages.study_plot import columns, draw, inspect_point, quantities
from traction_workbench.plots import style
from traction_workbench.project import builtin_project
from traction_workbench.studies.workbook import compute, example_input


def make_run(kind):
    body = example_input(kind)
    return {"id": kind, "kind": kind, "task": {"input": body}, "result": compute(kind, body, builtin_project())}


def render(run, key):
    with style.using("light"):
        fig = Figure(figsize=(6, 3), layout="constrained")
        canvas = FigureCanvasAgg(fig)
        draw(fig, run, key)
        canvas.draw()
    return fig.axes[0]


@pytest.mark.parametrize("kind", ["requirement", "experiment", "correlation"])
def test_plot_csv_cursor_consistency(kind):
    run = make_run(kind)
    key = quantities(run)[0][1]
    ax = render(run, key)
    data = columns(run, key)
    if kind == "requirement":
        a, b = ax.collections[0].get_offsets()[0]
        assert a in data["id_peak_A"] and b in data["iq_peak_A"]
        message = inspect_point(run, key, a, b)
        assert f"{b:.7g}" in message
    elif kind == "experiment":
        name = key.split("/")[0]
        assert list(ax.lines[0].get_xdata()) == [data["min_" + name][0], data["max_" + name][0]]
        a, b = ax.lines[0].get_xdata()[0], ax.lines[0].get_ydata()[0]
        message = inspect_point(run, key, a, b)
        assert data["candidate"][0] in message and f"{a:.7g}" in message
    else:
        row = next(s for s in run["result"]["rows"] if s["split"] == "holdout" and not s["excluded"])
        a, b = row["i_dc_A"], row["calibrated_residual_V"]
        assert b in data["calibrated_residual_V"]
        message = inspect_point(run, key, a, b)
        assert f"CSV #{row['line']}" in message and f"{b:.7g}" in message
    assert set(data["run_id"]) == {run["id"]}


def test_fault_samples_events_and_requirement_limits_share_the_evaluator_port():
    run = make_run("protection")
    data = columns(run, "v_dc")
    ax = render(run, "v_dc")
    np.testing.assert_allclose(ax.lines[0].get_xdata(), data["t_ms"])
    np.testing.assert_allclose(ax.lines[0].get_ydata(), run["result"]["trace"]["v_dc"])
    event = next(e for e in run["result"]["events"] if e["kind"] == "detection")
    message = inspect_point(run, "v_dc", event["t"] * 1000, 780)
    assert event["source"] in message and "TSR" in message
    keys = [k for _, k in quantities(run) if k.startswith("tsr/")]
    for key in keys:
        pos = key.split("/")[1]
        req = next(t for t in run["result"]["evaluation"]["tsr"] if t["id"] == pos)
        metric = columns(run, key)
        assert len(metric["t_ms"]) == len(data["t_ms"])
        if req["type"] == "bound" and req["criterion"]["quantity"] == "i_bat_charge":
            # Normal discharge appears NEGATIVE on this charge-oriented evaluator port.
            samples = next(v for k, v in metric.items() if k not in ("run_id", "t_ms"))
            np.testing.assert_allclose(samples, -np.array(run["result"]["trace"]["i_bat"]))
        assert pos in inspect_point(run, key, event["t"] * 1000, 1)
    comparison = columns(run, "compare/v_dc")
    ax = render(run, "compare/v_dc")
    rows = run["result"]["comparison"]["rows"]
    assert len(ax.lines) == len(rows) and len(comparison["candidate"]) == sum(len(row["trace"]["t"]) for row in rows)
    for curve, row in zip(ax.lines, rows):
        np.testing.assert_allclose(curve.get_ydata(), row["trace"]["v_dc"])
    last = rows[-1]["trace"]
    msg = inspect_point(run, "compare/v_dc", last["t"][-1] * 1000, last["v_dc"][-1])
    assert f"{last['v_dc'][-1]:.7g}" in msg


def test_observation_gap_and_unassessed_candidates_do_not_become_zero_points():
    run = {"id": "gap", "kind": "protection", "result": {"trace": {"t": [0., .001, .010], "v_dc": [300, 301, 302]},
                                                        "precision": {"h_max_s": .001}}}
    ax = render(run, "v_dc")
    assert np.isnan(ax.lines[0].get_xdata()[2])
    assert "1" in inspect_point(run, "v_dc", 5., 300) and "10" in inspect_point(run, "v_dc", 5., 300)
    r = make_run("experiment")
    key = quantities(r)[0][1]
    metric = key.split("/")[0]
    rows = r["result"]["candidates"]
    rows[1] = copy.deepcopy(rows[1])
    rows[1]["intervals"][metric] = None
    ax = render(r, key)
    assert len(ax.lines) == len(rows) - 1
    assert columns(r, key)["min_" + metric][1] is None
