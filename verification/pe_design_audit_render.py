"""Offline Chromium print of the independently exercised supplier and design review reports."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil


def main():
    import pymupdf
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory",
        type=Path,
        help="directory with customer-review.html and supplier-response.html",
    )
    parser.add_argument("--chromium", default=shutil.which("chromium"))
    args = parser.parse_args()
    out = args.directory.resolve()
    receipt = {}
    calls = []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=args.chromium, args=["--disable-dev-shm-usage"]
        )
        receipt["chromium"] = browser.version
        reports = ["customer-review", "supplier-response"]
        reports += [
            k
            for k in ("numeric-decision", "mixed-decision")
            if (out / (k + ".html")).exists()
        ]
        for kind in reports:
            raw = (out / (kind + ".html")).read_bytes()
            page = browser.new_page(
                viewport={"width": 1366, "height": 900}, device_scale_factor=1
            )

            def offline(route):
                calls.append(route.request.url)
                route.abort()

            page.route("**/*", offline)
            page.set_content(raw.decode("utf-8"), wait_until="load")
            page.evaluate("document.fonts.ready")
            screen = []
            for width in (1366, 800):
                page.set_viewport_size({"width": width, "height": 900})
                screen.append(
                    page.evaluate("""() => ({
                  width:innerWidth, document_width:document.documentElement.scrollWidth,
                  table_count:document.querySelectorAll('table').length,
                  overflow_table_count:[...document.querySelectorAll('table')].filter(t=>t.getBoundingClientRect().right>innerWidth+1).length,
                  page_title:document.title, css_fonts:getComputedStyle(document.body).fontFamily})""")
                )
            page.set_viewport_size({"width": 1366, "height": 900})
            page.screenshot(path=str(out / (kind + "-screen.png")))
            pdf = out / (kind + ".pdf")
            page.pdf(
                path=str(pdf),
                format="A4",
                print_background=True,
                margin={k: "11mm" for k in ("left", "right", "top", "bottom")},
            )
            with pymupdf.open(pdf) as doc:
                txt = "\n".join(p.get_text() for p in doc)
                pages = []
                numeric_tokens = {}
                out_of_page = []
                for i, sheet in enumerate(doc):
                    words = sheet.get_text(
                        "words", clip=pymupdf.Rect(-2000, -2000, 3000, 3000)
                    )
                    bad = [
                        w[4]
                        for w in words
                        if w[0] < -1
                        or w[2] > sheet.rect.width + 1
                        or w[1] < -1
                        or w[3] > sheet.rect.height + 1
                    ]
                    if bad:
                        out_of_page.append(
                            {"page": i + 1, "examples": bad[:3], "count": len(bad)}
                        )
                    found = {
                        t: len([w for w in words if t in w[4]])
                        for t in [
                            "84.7006",
                            "156.936",
                            "228.841",
                            "250000",
                            "68",
                            "dBA",
                            "12000000",
                            "3600000",
                        ]
                    }
                    for t, count in found.items():
                        if count:
                            numeric_tokens.setdefault(t, []).append(i + 1)
                    pages.append(
                        {
                            "page": i + 1,
                            "words": len(words),
                            "width_pt": sheet.rect.width,
                            "height_pt": sheet.rect.height,
                        }
                    )
                doc[0].get_pixmap(dpi=110).save(out / (kind + "-printed-page1.png"))
                assert all(p["words"] > 2 for p in pages), "empty PDF sheet"
                assert not out_of_page, out_of_page
                assert "QA-EAX-58" in txt
                if kind != "numeric-decision":
                    assert "250000" in txt and "dBA" in txt
                if kind == "customer-review":
                    assert "REPEAT" in txt and "C140" in txt and "C30" in txt
                elif kind == "supplier-response":
                    # The PDF must preserve an explicit conditional amount, quantity and its status.
                    flattened = txt.replace(",", "").replace(" ", "").replace("\n", "")
                    assert (
                        "12000000" in flattened
                        and "3600000" in flattened
                        and "EUR" in txt
                    )
                else:
                    assert "C140" in txt and "C30" in txt and "LAUNCH" in txt
                receipt[kind] = {
                    "html_sha256": sha256(raw).hexdigest(),
                    "pdf_sha256": sha256(pdf.read_bytes()).hexdigest(),
                    "a4_pages": len(pages),
                    "min_words_per_page": min(p["words"] for p in pages),
                    "first_sheet_size_pt": [
                        pages[0]["width_pt"],
                        pages[0]["height_pt"],
                    ],
                    "out_of_page_word_groups": out_of_page,
                    "selected_digit_tokens_to_pages": numeric_tokens,
                    "screen_geometry": screen,
                }
            page.close()
        browser.close()
    assert calls == [], calls
    receipt["network_requests"] = calls
    (out / "render.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n"
    )
    print(
        json.dumps(
            {k: v.get("a4_pages") for k, v in receipt.items() if isinstance(v, dict)}
        )
    )


if __name__ == "__main__":
    main()
