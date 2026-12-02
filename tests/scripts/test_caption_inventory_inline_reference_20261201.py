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
