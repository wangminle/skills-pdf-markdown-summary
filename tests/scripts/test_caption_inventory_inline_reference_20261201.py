"""题注对账回归：同一行中被 PDF 拆成多个文本片段的正文引用。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import fitz
import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "skills" / "pdf-markdown-summary" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core.extract_pdf_assets import main as extract_main
from lib.assess import expected_captions_from_index, expected_captions_from_page_text
from lib.caption_detection import build_caption_index


FONT = "Times-Roman"


def _insert_fragments(page: fitz.Page, fragments: tuple[str, ...], y: float = 100) -> None:
    x = 72.0
    for fragment in fragments:
        page.insert_text((x, y), fragment, fontname=FONT, fontsize=10)
        # PDF 原生提取在此间距把同一物理行的片段拆成一个块内的多条 line。
        x += fitz.get_text_length(fragment, fontname=FONT, fontsize=10) + 10.0


@pytest.mark.parametrize(
    ("fragments", "ident"),
    [
        (("The samples are listed in", "Table1", "and are drawn from a held-out set."), "1"),
        (("Categories shown in", "Table 3.", "The results show that"), "3"),
    ],
)
def test_inventory_omits_split_inline_references(
    tmp_path: Path, fragments: tuple[str, ...], ident: str,
) -> None:
    pdf_path = tmp_path / "body.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=612, height=792)
        _insert_fragments(page, fragments)
        page.insert_text((72, 113), "the answers show substantial lexical divergence.", fontname=FONT, fontsize=10)
        page.insert_text((72, 345), "Table 7", fontname=FONT, fontsize=10)
        page.insert_text((72, 380), "Model         Results", fontname=FONT, fontsize=10)
        page.insert_text((72, 393), "Baseline      82.4", fontname=FONT, fontsize=10)
        doc.save(pdf_path)

    with fitz.open(pdf_path) as doc:
        native_lines = doc[0].get_text("dict")["blocks"][0]["lines"]
        assert ["".join(span["text"] for span in line["spans"]) for line in native_lines][:3] == list(fragments)
        index_keys = {(item.kind, item.ident) for item in expected_captions_from_index(build_caption_index(doc))}
        text_keys = {(item.kind, item.ident) for item in expected_captions_from_page_text(doc)}

    out = tmp_path / "images"
    assert extract_main([
        "--pdf", str(pdf_path), "--out-dir", str(out), "--out-text", str(tmp_path / "text" / "body.txt"),
        "--preset", "robust",
    ]) == 0
    data = json.loads((out / "index.json").read_text(encoding="utf-8"))
    keys = {(item["type"], item["id"]) for item in data["items"]}
    assert keys == {("table", "7")}
    assert ("table", ident) not in index_keys | text_keys
    assert ("table", "7") in text_keys


@pytest.mark.parametrize(
    ("caption", "same_baseline"),
    [
        ("Table 7", False),
        ("Table 7. Results", False),
        ("Table 7: Results", True),
        ("Figure 7 | Results", True),
    ],
)
def test_inventory_keeps_genuine_caption_with_nearby_body(caption: str, same_baseline: bool) -> None:
    with fitz.open() as doc:
        page = doc.new_page()
        body = "The sample and its categories are listed in"
        if same_baseline:
            _insert_fragments(page, (body, caption))
        else:
            page.insert_text((72, 85), body, fontname=FONT, fontsize=10)
            page.insert_text((72, 100), caption, fontname=FONT, fontsize=10)
        items = expected_captions_from_page_text(doc)
    assert [(item.ident, item.text) for item in items] == [("7", caption)]


@pytest.mark.parametrize("gap", [9, 12])
def test_inventory_keeps_period_caption_across_narrow_gutter(tmp_path: Path, gap: float) -> None:
    pdf_path = tmp_path / "two-columns.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=612, height=792)
        for index in range(4):
            page.insert_text((60, 65 + 13 * index), "This is the left-column body of the document.", fontsize=10)
            page.insert_text((311, 65 + 13 * index), "This is the right column before the chart.", fontsize=10)
        body = "To compare the classifier metrics, we include the test data in"
        caption = "Figure 1. Proposed classifier with multiple features."
        body_x = 311 - gap - fitz.get_text_length(body, fontsize=10)
        page.insert_text((body_x, 152), body, fontsize=10)
        page.insert_text((311, 152), caption, fontsize=10)
        page.draw_rect(fitz.Rect(315, 174, 545, 294), fill=(0.2, 0.5, 0.7))
        for index in range(11):
            page.insert_text((60, 165 + 13 * index), "Appendix A. It is followed by more on the left.", fontsize=10)
        for index in range(6):
            page.insert_text((311, 320 + 13 * index), "This is the right column after the chart.", fontsize=10)

        # PyMuPDF 确实把两列的文字并在一个原生块里，否则未覆盖 BUG-289。
        assert any(
            ["".join(span["text"] for span in line["spans"]) for line in block.get("lines", [])][:2]
            == [body, caption]
            for block in page.get_text("dict")["blocks"]
        )
        doc.save(pdf_path)

    out = tmp_path / "images"
    assert extract_main([
        "--pdf", str(pdf_path), "--out-dir", str(out),
        "--out-text", str(tmp_path / "text" / "paper.txt"), "--preset", "robust",
    ]) == 0
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    assert [(item["id"], item["status"]) for item in index["items"]] == [("1", "accepted")]
    assert index["inventory"]["expected"] == 1
    assert index["inventory"]["unexpected_count"] == 0
