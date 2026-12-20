"""Markdown resume → clean, ATS-friendly PDF (single column, real selectable text, standard
headings, no images/tables) via headless Chromium (Playwright)."""
from __future__ import annotations

import html
import re
from pathlib import Path

import markdown

CSS = """
@page { size: Letter; margin: 0.4in 0.55in; }
* { box-sizing: border-box; }
body { font-family: -apple-system, "Helvetica Neue", Arial, sans-serif; font-size: 10pt; line-height: 1.28;
       color: #111; margin: 0; }
h1 { font-size: 19pt; margin: 0 0 2pt; letter-spacing: .2pt; }
h1 + p { margin: 0 0 5pt; color: #333; }
h2 { font-size: 11pt; text-transform: uppercase; letter-spacing: .8pt; border-bottom: 1px solid #999;
     padding-bottom: 1pt; margin: 8pt 0 4pt; }
h3 { font-size: 10.3pt; margin: 5pt 0 0; }
h3 + p { margin: 0 0 1pt; color: #444; }
p { margin: 0 0 3pt; }
ul { margin: 1pt 0 3pt 14pt; padding: 0; }
li { margin: 0 0 1pt; }
a { color: #1a4a8a; text-decoration: none; }
h3.row { display: flex; justify-content: space-between; gap: 12pt; }
h3 .when { font-weight: normal; color: #444; font-size: 10pt; white-space: nowrap; }
"""


# Tighter steps tried, in order, when a one-page document would spill onto page 2 (never below 9.3pt).
FIT_STEPS = [
    "",
    "body{font-size:9.7pt;line-height:1.24} h2{margin:6pt 0 3pt} h3{margin:4pt 0 0} li{margin:0}",
    "body{font-size:9.3pt;line-height:1.2} h2{margin:5pt 0 2pt} h3{margin:3pt 0 0} li{margin:0} @page{margin:0.35in 0.5in}",
    # Tightest (≈ the user's own 1-page PDF): never smaller than 9pt, so it stays readable.
    "body{font-size:9pt;line-height:1.16} h2{margin:4pt 0 2pt} h3{margin:2pt 0 0} h3 .when{font-size:9pt} "
    "h3+p{margin:0} li{margin:0} p{margin:1pt 0} @page{margin:0.3in 0.45in}",
]


def md_to_html(md_text: str, title: str = "Resume", extra_css: str = "") -> str:
    body = markdown.markdown(md_text, extensions=["extra", "sane_lists"])
    # A short date line right under a role/project heading goes on the heading's right edge (saves a line each).
    body = re.sub(r"<p><(em|strong)>([^<]{1,40})</\1></p>",            # "*May 2026*" is a date line too
                  lambda m: f"<p>{m.group(2)}</p>" if re.fullmatch(r"[\w .,–-]*\b(19|20)\d\d\b[\w .,–-]*|.*present", m.group(2), re.I)
                  else m.group(0), body)
    body = re.sub(r"<h3>(.*?)</h3>\s*<p>([^<]{1,40})</p>",
                  lambda m: f'<h3 class="row"><span>{m.group(1)}</span><span class="when">{m.group(2)}</span></h3>'
                  if re.search(r"\b(19|20)\d\d\b|present", m.group(2), re.I) else m.group(0), body)
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title>"
            f"<style>{CSS}{extra_css}</style></head><body>{body}</body></html>")


def pdf_pages(path: Path) -> int:
    """Page count from the PDF's own page objects (no extra dependency)."""
    return len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", path.read_bytes()))


def render_pdf(md_text: str, out: Path, one_page: bool = False) -> Path:
    """Render to PDF. With one_page, a document that spills onto page 2 is re-rendered with slightly
    tighter type (FIT_STEPS); if even the tightest step is longer, the last render is kept."""
    from playwright.sync_api import sync_playwright

    out.parent.mkdir(parents=True, exist_ok=True)
    steps = FIT_STEPS if one_page else FIT_STEPS[:1]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            for extra in steps:
                page_html = md_to_html(md_text, out.stem.replace("_", " "), extra)
                page.set_content(page_html, wait_until="load")
                page.pdf(path=str(out), format="Letter", print_background=True, prefer_css_page_size=True)
                if pdf_pages(out) <= 1:
                    break
        finally:
            browser.close()
    (out.with_suffix(".html")).write_text(page_html, encoding="utf-8")
    return out
