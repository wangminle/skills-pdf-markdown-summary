"""DocLayout-YOLO 真实裁剪回归，验证图表内容与相邻正文的去向。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import fitz
import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "skills/pdf-markdown-summary/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from core.pdf_to_markdown import main as convert
from lib.figure_post import trim_figure_top_equation_number_fragment


PDF = ROOT / "design/2-ref/2410.12628v1-DocLayout-YOLO.pdf"


@pytest.fixture(scope="module")
def doclayout_conversion(tmp_path_factory):
    out = tmp_path_factory.mktemp("doclayout-crops")
    markdown = out / "paper.md"
    assert convert(["--pdf", str(PDF), "--out", str(markdown), "--tables", "screenshot"]) == 0
    index = json.loads((out / "images/index.json").read_text(encoding="utf-8"))
    by_kind_and_id = {(item["type"], item["id"]): item for item in index["items"]}
    return by_kind_and_id, markdown.read_text(encoding="utf-8")


def test_doclayout_table_7_keeps_complete_left_table_beside_prose(doclayout_conversion) -> None:
    assets, markdown = doclayout_conversion
    item = assets["table", "7"]
    assert item["status"] == "accepted"
    clip = fitz.Rect(item["final_bbox"])
    assert clip.x1 < 276.4
    with fitz.open(PDF) as pdf:
        table = pdf[11].get_text(clip=clip)
    for cell in ("Type", "Source", "Training", "Testing", "Academic", "Textbook", "Analysis", "Financial", "2472", "592"):
        assert cell in table
    assert "The distribution" not in table
    assert "and sources of documents in each subset are detailed in" in markdown
    assert "egory are detailed in Table 8." in markdown
    assert "../images/Table_7_" in markdown or "images/Table_7_" in markdown


def test_doclayout_table_8_does_not_swallow_next_appendix_headings(doclayout_conversion) -> None:
    assets, markdown = doclayout_conversion
    item = assets["table", "8"]
    assert item["status"] == "accepted"
    clip = fitz.Rect(item["final_bbox"])
    assert 416.3 <= clip.y1 <= 438.36
    with fitz.open(PDF) as pdf:
        table = pdf[11].get_text(clip=clip)
    for cell in ("Category", "Interpretation", "Training", "Testing", "Table", "Formula caption"):
        assert cell in table
    assert "ALGORITHM OF LAYOUT GENERATION" not in table
    assert re.search(r"(?m)^(?:#+ )?A\.2[ \n]+(?:\*\*)?MESH-CANDIDATE BESTFIT", markdown, re.I)
    assert re.search(r"(?m)^(?:#+ )?A\.2\.1[ \n]+(?:\*\*)?ALGORITHM OF LAYOUT GENERATION", markdown, re.I)


def test_doclayout_figure_5_excludes_formula_corner_and_keeps_top_art(doclayout_conversion) -> None:
    assets, markdown = doclayout_conversion
    item = assets["figure", "5"]
    assert item["status"] == "accepted"
    clip = fitz.Rect(item["final_bbox"])
    with fitz.open(PDF) as pdf:
        page = pdf[4]
        number_bbox = next(
            fitz.Rect(line["bbox"])
            for block in page.get_text("dict")["blocks"]
            for line in block.get("lines", [])
            if "".join(span["text"] for span in line.get("spans", [])).strip() == "(3)"
        )
        top_panel = next(
            fitz.Rect(draw["rect"])
            for draw in page.get_drawings()
            if 405 < draw["rect"].x0 < 406 and 515 < draw["rect"].y0 < 517
        )
        assert clip.contains(top_panel)
    assert (clip & number_bbox).is_empty
    assert "images/Figure_5_" in markdown


def test_doclayout_figure_9_keeps_adjacent_prose_in_markdown(doclayout_conversion) -> None:
    assets, markdown = doclayout_conversion
    item = assets["figure", "9"]
    assert item["status"] == "accepted"
    assert fitz.Rect(item["final_bbox"]).x0 > 335.6
    assert "Specifically, for data less than 100K, there is a consis-" in markdown
    assert "images/Figure_9_" in markdown


def test_figure_edge_trim_keeps_graphics_and_isolated_panel_number() -> None:
    clip = fitz.Rect(399, 509.5, 511.1, 654.5)
    preceding = (fitz.Rect(492.4, 485, 504, 495), 10, "(2)")
    fragment = (fitz.Rect(492.4, 501.6, 504, 511.5), 10, "(3)")
    top_art = fitz.Rect(405.4, 516, 460.5, 562.3)
    art_crossing_trim = fitz.Rect(415, 509, 435, 525)
    assert trim_figure_top_equation_number_fragment(clip, [fragment], [top_art]) == clip
    assert trim_figure_top_equation_number_fragment(
        clip, [preceding, fragment], [top_art, art_crossing_trim],
    ) == clip
    trimmed = trim_figure_top_equation_number_fragment(clip, [preceding, fragment], [top_art])
    assert trimmed.contains(top_art)
    assert (trimmed & fragment[0]).is_empty
