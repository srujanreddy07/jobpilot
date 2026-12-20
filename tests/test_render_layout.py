"""Resume layout: dates sit on the heading row, after the title in reading order (ATS parsers read DOM order)."""
from jobpilot.render import md_to_html


def test_date_moves_onto_heading_row_in_order():
    html = md_to_html("## Experience\n\n### Data Scientist — Acme\n\nMay 2026 – November 2026\n\n- Did things.\n")
    assert '<h3 class="row"><span>Data Scientist — Acme</span><span class="when">May 2026 – November 2026</span></h3>' in html


def test_non_date_paragraph_is_left_alone():
    html = md_to_html("### Project X\n\nA short note\n\n- Bullet\n")
    assert '<h3>Project X</h3>' in html and "<p>A short note</p>" in html


def test_one_page_fit_and_page_count(tmp_path):
    from jobpilot.render import pdf_pages, render_pdf
    long_md = "# Name\n\n" + "\n".join(f"- bullet line number {i} with some realistic resume words in it" for i in range(62))
    a = render_pdf(long_md, tmp_path / "plain.pdf")
    b = render_pdf(long_md, tmp_path / "fit.pdf", one_page=True)
    assert pdf_pages(a) == 2 and pdf_pages(b) == 1
