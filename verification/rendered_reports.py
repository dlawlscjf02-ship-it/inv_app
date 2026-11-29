"""Measure delivered reports with MuPDF and desktop Chromium. No solver is invoked.

Run with a separate review environment with PyMuPDF, Pillow, Playwright and a
local Chromium binary. Each command writes a screenshot and a small JSON report.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path


def pdf(source, screenshot):
    import pymupdf
    from PIL import Image

    outside = []
    with pymupdf.open(source) as document:
        for page in document:
            words = page.get_text("words", clip=pymupdf.Rect(-2000, -2000, 3000, 3000))
            for x0, y0, x1, y1, word, *_ in words:
                if x0 < -1 or x1 > page.rect.width + 1 or y0 < -1 or y1 > page.rect.height + 1:
                    outside.append({"page": page.number + 1, "word": word})
        first = document[0]
        pixmap = first.get_pixmap(colorspace=pymupdf.csRGB, dpi=72)
        pixmap.save(screenshot)
        with Image.open(screenshot) as image:
            # Fixed A4 summary-template title region. No axes, body text or border are in this crop.
            hist = image.convert("L").crop((30, 28, 284, 61)).histogram()
        return {"pages": len(document), "fonts": sorted({f[3] for page in document for f in page.get_fonts()}),
                "words_outside_page_1pt_tolerance": outside, "title_dark_pixels_72dpi": sum(hist[:165]),
                "extracted_title": "엔지니어링 의사결정 기록" in first.get_text(),
                "case_REQ_TS_012": "REQ-TS-012" in first.get_text()}


def html(source, screenshot, browser_path):
    from playwright.sync_api import sync_playwright

    if not browser_path:
        raise ValueError("specify the Chromium executable with --browser")
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=browser_path, args=["--disable-dev-shm-usage"])
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 850}, device_scale_factor=1)
            requested = []

            def offline(route):
                requested.append(route.request.url)
                route.abort()

            page.route("**/*", offline)
            page.set_content(source.read_text(encoding="utf-8"), wait_until="load")
            layouts = []
            for width in (1280, 800):
                page.set_viewport_size({"width": width, "height": 850 if width == 1280 else 650})
                if width == 800 and page.locator("details").count():
                    page.locator("details").first.evaluate("element => {element.open = true}")
                layouts.append(page.evaluate("""() => ({
                    viewport: innerWidth, document_width: document.documentElement.scrollWidth,
                    headings: document.querySelectorAll('h1, h2').length,
                    tables: document.querySelectorAll('table').length,
                    elements_past_right_edge: [...document.querySelectorAll('article, table, th, td')]
                        .filter(e => e.offsetWidth && e.getBoundingClientRect().right > innerWidth + 1).length
                })"""))
                if width == 1280:
                    page.screenshot(path=str(screenshot))
            return {"title": page.title(), "browser": browser.version, "layouts": layouts,
                    "requested_external_resources": requested}
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("screenshot", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--browser", default=shutil.which("chromium"))
    args = parser.parse_args()
    source = args.source.resolve()
    if source.suffix.lower() == ".pdf":
        report = pdf(source, args.screenshot)
    elif source.suffix.lower() == ".html":
        report = html(source, args.screenshot, args.browser)
    else:
        parser.error("choose a PDF or HTML report")
    report = {"file": source.name, "sha256": hashlib.sha256(source.read_bytes()).hexdigest(), **report}
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
