"""Render the report as a reader sees it. A searchable Unicode map can accompany blank glyphs."""
from __future__ import annotations

import shutil
import subprocess

import pytest


def test_hangul_is_printed_inside_the_actual_pdf_page(tmp_path):
    renderer = shutil.which("pdftoppm")
    if renderer is None:
        pytest.skip("Poppler required for the independent PDF raster check")
    from matplotlib.backends.backend_pdf import PdfPages
    from PIL import Image, ImageOps
    from traction_workbench.plots.style import using
    from traction_workbench.report_pdf import _Page

    path = tmp_path / "hangul.pdf"
    with using("light"), PdfPages(path) as pdf:
        sheet = _Page(pdf, "설계 판단 근거")
        # Long unspaced runs must also fit within the printed margin.
        sheet.text("측정조건" * 110, width=120, size=11)
        sheet.flush()
    subprocess.run([renderer, "-singlefile", "-png", "-r", "72", str(path), str(tmp_path / "page")],
                   check=True, capture_output=True)
    with Image.open(tmp_path / "page.png") as image:
        dark = ImageOps.invert(image.convert("L")).point(lambda px: 255 if px > 96 else 0)
        title = dark.crop((0, 0, dark.width, 65)).getbbox()
        assert title and title[2] - title[0] > 50
        content = dark.getbbox()
        assert content and content[2] <= 0.95 * dark.width
