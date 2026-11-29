"""Render the four linked views from the actual synthetic study results."""

import argparse
from pathlib import Path

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from traction_workbench.desktop.pages.study_plot import draw
from traction_workbench.plots import style
from traction_workbench.project import builtin_project
from traction_workbench.studies.workbook import compute, example_input


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    project = builtin_project()
    with style.using("light"):
        fig = Figure(figsize=(12, 7), layout="constrained")
        FigureCanvasAgg(fig)
        for cell, (kind, key) in zip(fig.subfigures(2, 2).flat, [
            ("requirement", "dq"), ("experiment", "system_loss_W/0"),
            ("protection", "v_dc"), ("correlation", "residual"),
        ]):
            body = example_input(kind)
            if kind == "protection":
                body["candidates"] = []  # only the primary trace is plotted
            run = {"kind": kind, "task": {"input": body}, "result": compute(kind, body, project)}
            draw(cell, run, key)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(args.output, dpi=125)


if __name__ == "__main__":
    main()
