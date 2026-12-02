"""BUG-294：比较版面内的嵌入原文只作示例，不计入当前论文的图表库存。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import fitz
import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "skills" / "pdf-markdown-summary" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core.extract_pdf_assets import main as extract_main  # noqa: E402
from lib.assess import expected_captions_from_index, expected_captions_from_page_text  # noqa: E402
from lib.caption_detection import build_caption_index  # noqa: E402


def _add_comparison_page(
    page: fitz.Page, *, marker: str = "Original Document", panel_count: int = 4, caption_size: float = 6.5,
) -> None:
    frames = (
        fitz.Rect(108, 110, 302, 389),
        fitz.Rect(307, 110, 501, 389),
        fitz.Rect(108, 402, 302, 681),
        fitz.Rect(307, 402, 501, 681),
    )
    labels = (marker, "Method One", "Method Two", "Method Three")
    for frame, label in zip(frames[:panel_count], labels):
        page.draw_rect(frame, color=(0.5, 0.5, 0.5), width=0.8)
        page.insert_text((frame.x0 - 2, frame.y0 + 5), label, fontsize=9)
    page.insert_text((123, 175), "Introduction from the source article", fontsize=7)
    page.insert_text((123, 186), "The method compares four independent chemical structures.", fontsize=7)
    page.draw_rect(fitz.Rect(123, 250, 286, 291), fill=(0.3, 0.4, 0.5))
    page.insert_text((123, 303), "Figure 1. Structures examined here.", fontsize=caption_size)


def _add_outer_figure(page: fitz.Page, ident: str, title: str) -> None:
    page.draw_rect(fitz.Rect(116, 140, 478, 252), fill=(0.2, 0.4, 0.6))
    page.insert_text((116, 265), f"Figure {ident}: {title}.", fontsize=10)


@pytest.mark.parametrize("smart_detection", [True, False])
def test_comparison_panels_keep_host_figure_and_drop_nested_example(
    tmp_path: Path, smart_detection: bool,
) -> None:
    source = tmp_path / "comparison.pdf"
    with fitz.open() as doc:
        _add_outer_figure(doc.new_page(width=612, height=792), "1", "Host method")
        page = doc.new_page(width=612, height=792)
        _add_comparison_page(page)
        page.insert_text((108, 713), "Figure A1: Comparison of parsing results.", fontsize=10)
        _add_outer_figure(doc.new_page(width=612, height=792), "1", "A separate same-number figure")
        doc.save(source)

    expected = {("1", 1), ("A1", 2), ("1", 3)}
    with fitz.open(source) as doc:
        assert {(item.ident, item.page) for item in expected_captions_from_index(build_caption_index(doc))} == expected
        assert {(item.ident, item.page) for item in expected_captions_from_page_text(doc)} == expected

    output = tmp_path / "images"
    args = [
        "--pdf", str(source), "--out-dir", str(output), "--out-text", str(tmp_path / "text" / "paper.txt"),
        "--preset", "robust", "--allow-continued",
    ]
    if not smart_detection:
        args.append("--no-smart-caption-detection")
    assert extract_main(args) == 0
    index = json.loads((output / "index.json").read_text(encoding="utf-8"))
    assert {(item["id"], item["page"]) for item in index["items"]} == expected
    assert index["inventory"]["expected"] == 3
    assert all("Structures_examined_here" not in file.name for file in output.glob("*.png"))


@pytest.mark.parametrize(
    "options",
    [
        {"marker": "Source Research Presentation"},
        {"panel_count": 1},
        {"caption_size": 9},
    ],
)
def test_caption_kept_without_complete_embedded_example_evidence(options: dict) -> None:
    with fitz.open() as doc:
        _add_comparison_page(doc.new_page(width=612, height=792), **options)
        sources = (
            expected_captions_from_index(build_caption_index(doc)),
            expected_captions_from_page_text(doc),
        )
    assert all([(item.ident, item.page) for item in items] == [("1", 1)] for items in sources)
