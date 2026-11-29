"""Render the report as a reader sees it. A searchable Unicode map can accompany blank glyphs."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

import pytest


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="uses Linux fontconfig to isolate platform fonts")
def test_qt_renders_korean_on_a_team_machine_with_only_latin_fonts(tmp_path):
    mpl = pytest.importorskip("matplotlib")
    pytest.importorskip("PySide6")
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    shutil.copyfile(Path(mpl.get_data_path()) / "fonts" / "ttf" / "DejaVuSans.ttf", fonts / "Latin.ttf")
    config = tmp_path / "fonts.conf"
    config.write_text(f"<fontconfig><dir>{escape(str(fonts))}</dir>"
                      f"<cachedir>{escape(str(tmp_path / 'cache'))}</cachedir></fontconfig>", encoding="utf-8")
    probe = """from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QFontDatabase, QTextLayout
from traction_workbench.desktop import theme
app = QApplication([])
assert not QFontDatabase.families(QFontDatabase.WritingSystem.Korean)
theme.apply(app)
layout = QTextLayout('설계', app.font())
layout.beginLayout()
layout.createLine()
layout.endLayout()
glyphs = [index for run in layout.glyphRuns() for index in run.glyphIndexes()]
assert len(glyphs) == 2 and all(index > 0 for index in glyphs), glyphs
"""
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", FONTCONFIG_FILE=str(config), XDG_CACHE_HOME=str(tmp_path),
               MPLCONFIGDIR=str(tmp_path / "matplotlib"))
    subprocess.run([sys.executable, "-c", probe], env=env, check=True, capture_output=True, text=True)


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
