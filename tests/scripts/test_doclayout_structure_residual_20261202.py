# -*- coding: utf-8 -*-
"""DocLayout-YOLO 合并章节与算法行号的正式 Markdown 回归。"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import fitz
import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "skills" / "pdf-markdown-summary" / "scripts"
SOURCE = ROOT / "design" / "2-ref" / "2410.12628v1-DocLayout-YOLO.pdf"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core.pdf_to_markdown import main  # noqa: E402


@pytest.fixture(scope="module")
def doclayout_conversion(tmp_path_factory):
    folder = tmp_path_factory.mktemp("doclayout-structure")
    output = folder / "paper.md"
    assert main(["--pdf", str(SOURCE), "--out", str(output), "--images", "off", "--tables", "off"]) == 0
    blocks = json.loads((folder / "text" / "markdown_blocks.json").read_text(encoding="utf-8"))["blocks"]
    return output.read_text(encoding="utf-8"), blocks


def test_merged_doclayout_numbered_bookmarks_split_into_headings(doclayout_conversion) -> None:
    markdown, blocks = doclayout_conversion
    headings = {(" ".join(item["text"].split()), item["page"]): item["level"]
                for item in blocks if item["type"] == "heading"}
    expected = [
        ("2 RELATED WORK", 3, 2),
        ("2.1 DOCUMENT LAYOUT ANALYSIS APPROACHES", 3, 3),
        ("2.2 DOCUMENT LAYOUT ANALYSIS DATASETS", 3, 3),
        ("3 DIVERSE DOCSYNTH-300K DATASET CONSTRUCTION", 3, 2),
        ("4.1 CONTROLLABLE RECEPTIVE MODULE", 5, 3),
        ("A.2 MESH-CANDIDATE BESTFIT", 12, 3),
        ("A.2.1 ALGORITHM OF LAYOUT GENERATION", 12, 4),
        ("A.2.3 OTHER DETAILS", 13, 4),
    ]
    for heading, page, level in expected:
        assert headings.get((heading, page)) == level
        assert f"{'#' * level} {heading}\n" in markdown
    assert [next(item["text"] for item in blocks if item["page"] == 3 and item["type"] == "paragraph"
                 and item["text"].startswith(prefix)).splitlines()[0]
            for prefix in ("Document Layout Analysis (DLA)", "Current document layout analysis datasets")] == [
                "Document Layout Analysis (DLA) focuses on identifying and locating different components within",
                "Current document layout analysis datasets, such as the IIT-CDIP (Lewis et al., 2006) with 42 million",
            ]


def test_doclayout_algorithm_keeps_every_numbered_statement_outside_headings(doclayout_conversion) -> None:
    markdown, blocks = doclayout_conversion
    page = [item for item in blocks if item["page"] == 13]
    start = next(index for index, item in enumerate(page) if item["text"].startswith("Algorithm 1:"))
    end = next(index for index, item in enumerate(page)
               if item["text"].startswith("5. Elastic Transformation"))
    actual = [" ".join(item["text"].split()) for item in page[start + 1:end]]
    with fitz.open(SOURCE) as document:
        native = document[12].get_text("dict")["blocks"]
    expected = []
    for block in native:
        if block["type"] == 0 and 121 <= block["bbox"][1] and block["bbox"][3] < 326:
            expected.append(" ".join(" ".join("".join(span["text"] for span in line["spans"])
                                             for line in block["lines"]).split()))
    assert [int(line.split()[0]) for line in expected] == list(range(1, 19))
    assert actual == expected
    assert all(item["type"] == "paragraph" for item in page[start + 1:end])
    assert not re.search(r"(?m)^##+ (?:[1-9]|1[0-8]) (?:while|end|return|Mg|foreach|fr|if|break|else)\b", markdown)
    assert any(item["text"].startswith("In the layout generation phase") for item in page)


def test_algorithm_label_does_not_demote_normal_numbered_list_or_section(tmp_path) -> None:
    pdf = tmp_path / "controls.pdf"
    with fitz.open() as document:
        page = document.new_page(width=600, height=800)
        page.insert_text((50, 145), "Algorithm 1: Written checklist", fontsize=10)
        page.insert_text((50, 160), "1. Read the complete input.", fontsize=10)
        page.insert_text((50, 175), "2. Record all relevant features.", fontsize=10)
        page.insert_text((50, 230), "5 Independent Section", fontsize=13, fontname="Times-Bold")
        page.insert_text((50, 256), "This body paragraph belongs to the independent section.", fontsize=10)
        document.save(pdf)
    output = tmp_path / "paper.md"
    assert main(["--pdf", str(pdf), "--out", str(output), "--images", "off", "--tables", "off"]) == 0
    blocks = json.loads((tmp_path / "text" / "markdown_blocks.json").read_text(encoding="utf-8"))["blocks"]
    assert any(item["type"] == "list" and any(line.startswith("1. Read") for line in item["text"].splitlines())
               for item in blocks)
    assert any(item["type"] == "list" and any(line.startswith("2. Record") for line in item["text"].splitlines())
               for item in blocks)
    assert any(item["type"] == "heading" and item["text"] == "5 Independent Section" for item in blocks)


@pytest.mark.parametrize("next_line", [False, True], ids=["same-baseline", "following-line"])
@pytest.mark.parametrize("title_layout", [True, False], ids=["section-style", "body-style"])
def test_number_and_uppercase_title_without_bookmarks(tmp_path, next_line, title_layout) -> None:
    pdf = tmp_path / "unbookmarked.pdf"
    with fitz.open() as document:
        page = document.new_page(width=600, height=800)
        number_y = 145
        title_x, title_y = (50, number_y + 13) if next_line else (75, number_y)
        section_size = 11 if title_layout else 10
        section_font = "Times-Bold" if title_layout else "Times-Roman"
        page.insert_text((50, number_y), "2.1", fontname="Times-Roman", fontsize=10)
        page.insert_text((title_x, title_y), "CROSS DOMAIN EVALUATION", fontname=section_font, fontsize=section_size)
        for n in range(3):
            page.insert_text((50, 185 + n * 14), "This paragraph establishes the ordinary text typography in the source file.",
                             fontname="Times-Roman", fontsize=10)
        document.save(pdf)
    output = tmp_path / "paper.md"
    assert main(["--pdf", str(pdf), "--out", str(output), "--images", "off", "--tables", "off"]) == 0
    blocks = json.loads((tmp_path / "text" / "markdown_blocks.json").read_text(encoding="utf-8"))["blocks"]
    rendered = output.read_text(encoding="utf-8")
    headings = [(" ".join(item["text"].split()), item["level"]) for item in blocks if item["type"] == "heading"]
    assert (("2.1 CROSS DOMAIN EVALUATION", 3) in headings) == title_layout
    assert ("### 2.1 CROSS DOMAIN EVALUATION\n" in rendered) == title_layout
    assert "This paragraph establishes" in rendered
