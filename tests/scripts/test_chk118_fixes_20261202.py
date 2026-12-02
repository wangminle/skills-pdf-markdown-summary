#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CHK-118 发现缺陷的回归测试（BUG-297 / BUG-298 / BUG-299 / BUG-300）。

覆盖范围：
1. BUG-297：纯白无描边画布过滤区分「仅覆盖插图本体的白色画布（保留）」与「压在正文段落上的溢出白底画布（过滤）」。
2. BUG-298：标准双栏页（num_columns>=2 且含左右两栏文本）跳过 wrapfigure 伴随正文收窄。
3. BUG-299：同 PDF 同目录默认重跑与 `--no-prune-images` 重跑原位替换自身旧图（无 `_1.png` 跳变与堆积），
   同时保护他文档未归属文件，并归一化 `reserved` 相对/绝对路径。
4. BUG-300：五项泛化缺口——带章节编号前缀书签与折行合并标题、算法独立 Input/Output 导语块、
   紧凑表后数字章节/单字母附录标题停止、单条公式 `(1)` 右上角残角裁切、`1×2` 并列内嵌原文面板。
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import fitz

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "skills" / "pdf-markdown-summary" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core import extract_pdf_assets, pdf_to_markdown  # noqa: E402
from lib.assess import expected_captions_from_index  # noqa: E402
from lib.caption_detection import build_caption_index  # noqa: E402
from lib.clip_limit import limit_clip_for_wrapped_side_text  # noqa: E402
from lib.extract_helpers import collect_draw_items  # noqa: E402
from lib.figure_post import trim_figure_top_equation_number_fragment  # noqa: E402
from lib.output import get_unique_path  # noqa: E402
from lib.table_refine import expand_table_clip_to_text_bounds  # noqa: E402


# ---------------------------------------------------------------------------
# BUG-297: 纯白无描边画布过滤不误删未覆盖正文的插图白底
# ---------------------------------------------------------------------------

def test_collect_draw_items_preserves_figure_white_canvas_without_body_prose() -> None:
    """LayoutLM p3 风格：溢出页边但未压在正文段落上的纯白插图画布必须保留。"""
    with fitz.open() as doc:
        page = doc.new_page(width=612, height=792)
        # 插图内部纯白无描边画布（左右微溢出页边，但 y=74..469 内无正文宽行）
        page.draw_rect(fitz.Rect(-46.5, 74.6, 654.8, 469.0), color=None, fill=(1.0, 1.0, 1.0))
        page.insert_text((260, 88), "Downstream Tasks", fontsize=10)
        # 正文段落位于画布下方
        for idx in range(4):
            page.insert_text(
                (72, 520 + idx * 14),
                "This is a standard body paragraph line situated cleanly below the figure canvas.",
                fontsize=10,
            )
        items = collect_draw_items(page)
        assert any(it.rect.y0 < 80.0 and it.rect.y1 > 460.0 for it in items)


def test_collect_draw_items_filters_white_canvas_covering_body_prose() -> None:
    """DocLayout-YOLO p3/p5 风格：压在多行正文段落上的纯白溢出画布仍须过滤。"""
    with fitz.open() as doc:
        page = doc.new_page(width=612, height=792)
        page.draw_rect(fitz.Rect(371.5, 492.5, 706.1, 789.4), color=None, fill=(1.0, 1.0, 1.0))
        for idx in range(5):
            page.insert_text(
                (108, 690 + idx * 14),
                "Full width body paragraph text overlapped on the right by an exported white canvas.",
                fontsize=10,
            )
        items = collect_draw_items(page)
        assert not any(it.rect.x1 > 650.0 and it.rect.y1 > 750.0 for it in items)


# ---------------------------------------------------------------------------
# BUG-298: 标准双栏页不误触发 wrapfigure 伴随正文横向收窄
# ---------------------------------------------------------------------------

def test_limit_clip_for_wrapped_side_text_skips_standard_two_column_page() -> None:
    page_rect = fitz.Rect(0, 0, 612, 792)
    caption = fitz.Rect(313.2, 488.9, 540.0, 511.5)
    clip = fitz.Rect(20.0, 182.9, 592.0, 482.9)
    text_lines = [
        (fitz.Rect(72.0, 340.0, 290.0, 350.0), 10.0, "Left column standard body line one with enough words."),
        (fitz.Rect(72.0, 354.0, 290.0, 364.0), 10.0, "Left column standard body line two with enough words."),
        (fitz.Rect(72.0, 368.0, 290.0, 378.0), 10.0, "Left column standard body line three with enough words."),
        (fitz.Rect(72.0, 382.0, 290.0, 392.0), 10.0, "Left column standard body line four with enough words."),
    ]
    two_col_units = [
        SimpleNamespace(column=0, bbox=fitz.Rect(72.0, 100.0 + i * 14, 290.0, 110.0 + i * 14))
        for i in range(4)
    ] + [
        SimpleNamespace(column=1, bbox=fitz.Rect(313.0, 100.0 + i * 14, 540.0, 110.0 + i * 14))
        for i in range(4)
    ]
    layout_model = SimpleNamespace(num_columns=2, text_units={0: two_col_units})
    out = limit_clip_for_wrapped_side_text(
        clip, caption, "above", page_rect, text_lines,
        layout_model=layout_model, page_num=0,
    )
    assert out == clip

    # 单栏模型（或未传 layout_model）时仍正常触发收窄
    single_col_model = SimpleNamespace(num_columns=1, text_units={0: []})
    clamped = limit_clip_for_wrapped_side_text(
        clip, caption, "above", page_rect, text_lines,
        layout_model=single_col_model, page_num=0,
    )
    assert clamped.x0 > 290.0


# ---------------------------------------------------------------------------
# BUG-299: 同目录重跑复用自身文件名、不跳变/堆积，且保护外部文件
# ---------------------------------------------------------------------------

def _make_simple_figure_pdf(path: Path) -> None:
    with fitz.open() as doc:
        page = doc.new_page(width=612, height=792)
        page.draw_rect(fitz.Rect(100, 140, 460, 300), fill=(0.25, 0.45, 0.65))
        page.insert_text((100, 320), "Figure 1: Sample chart for rerun stability.", fontsize=10)
        doc.save(path)


def test_same_dir_reextraction_keeps_stable_png_names_without_collision(
    tmp_path: Path, caplog,
) -> None:
    pdf = tmp_path / "rerun.pdf"
    _make_simple_figure_pdf(pdf)

    for mode, extra in [("default", []), ("no_prune", ["--no-prune-images"])]:
        out_dir = tmp_path / mode / "images"
        out_text = tmp_path / mode / "text" / "rerun.txt"
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            snapshots = []
            for _ in range(3):
                assert extract_pdf_assets.main([
                    "--pdf", str(pdf),
                    "--out-dir", str(out_dir),
                    "--out-text", str(out_text),
                    *extra,
                ]) == 0
                pngs = sorted(p.name for p in out_dir.glob("*.png"))
                idx_files = [
                    it["file"]
                    for it in json.loads((out_dir / "index.json").read_text(encoding="utf-8"))["items"]
                ]
                snapshots.append((pngs, idx_files))
        assert len(snapshots[0][0]) == 1
        assert all(s == snapshots[0] for s in snapshots)
        assert "_1.png" not in snapshots[0][0][0]
        assert not any("Filename collision" in rec.getMessage() for rec in caplog.records)


def test_reextraction_protects_foreign_png_and_get_unique_path_normalizes_reserved(
    tmp_path: Path, monkeypatch,
) -> None:
    pdf = tmp_path / "rerun.pdf"
    _make_simple_figure_pdf(pdf)
    out_dir = tmp_path / "shared" / "images"
    out_dir.mkdir(parents=True)
    foreign = out_dir / "Figure_1_Sample_chart_for_rerun_stability.png"
    foreign.write_bytes(b"FOREIGN_PNG_BYTES")

    assert extract_pdf_assets.main([
        "--pdf", str(pdf),
        "--out-dir", str(out_dir),
        "--out-text", str(tmp_path / "shared" / "text" / "rerun.txt"),
    ]) == 0
    assert foreign.read_bytes() == b"FOREIGN_PNG_BYTES"
    assert len(list(out_dir.glob("*.png"))) == 2

    # 相对路径与绝对路径在 reserved 集合中应一致识别碰撞
    monkeypatch.chdir(tmp_path)
    abs_reserved = {os.path.abspath(str(tmp_path / "rel_check.png"))}
    unique, collided = get_unique_path("rel_check.png", reserved=abs_reserved)
    assert collided is True
    assert unique == "rel_check_1.png"


# ---------------------------------------------------------------------------
# BUG-300: 五项泛化缺口回归
# ---------------------------------------------------------------------------

def test_split_numbered_headings_matches_numbered_bookmarks_and_wrapped_titles(tmp_path: Path) -> None:
    # 1) 带章节编号前缀的 Title Case 书签
    pdf1 = tmp_path / "numbered_bookmark.pdf"
    with fitz.open() as doc:
        p = doc.new_page(width=612, height=792)
        p.insert_text((50, 90), "1 Introduction", fontsize=13)
        p.insert_text((50, 110), "Intro body text to establish normal body font size here.", fontsize=10)
        p.insert_text((50, 140), "2.1", fontsize=11)
        p.insert_text((78, 140), "Related Work Overview", fontsize=11)
        p.insert_text((50, 152), "This paragraph immediately follows the subsection title inside the same block.", fontsize=10)
        p.insert_text((50, 164), "More body text establishing normal font size in this document.", fontsize=10)
        doc.set_toc([[1, "1 Introduction", 1], [2, "2.1 Related Work Overview", 1]])
        doc.save(pdf1)
    out1 = tmp_path / "out1" / "paper.md"
    assert pdf_to_markdown.main(["--pdf", str(pdf1), "--out", str(out1), "--images", "off", "--tables", "off"]) == 0
    assert "### 2.1 Related Work Overview" in out1.read_text(encoding="utf-8")

    # 2) 折行大写合并标题
    pdf2 = tmp_path / "wrapped_heading.pdf"
    with fitz.open() as doc:
        p = doc.new_page(width=612, height=792)
        p.insert_text((50, 140), "3.1", fontsize=11, fontname="Times-Bold")
        p.insert_text((78, 140), "VERY LONG SECTION TITLE THAT WRAPS", fontsize=11, fontname="Times-Bold")
        p.insert_text((50, 152), "ONTO A SECOND LINE", fontsize=11, fontname="Times-Bold")
        p.insert_text((50, 164), "This body paragraph immediately follows the wrapped heading.", fontsize=10)
        p.insert_text((50, 176), "Second line of body paragraph to establish body font size.", fontsize=10)
        p.insert_text((50, 188), "Third line of body paragraph to establish body font size.", fontsize=10)
        doc.save(pdf2)
    out2 = tmp_path / "out2" / "paper.md"
    assert pdf_to_markdown.main(["--pdf", str(pdf2), "--out", str(out2), "--images", "off", "--tables", "off"]) == 0
    md2 = out2.read_text(encoding="utf-8")
    assert "### 3.1 VERY LONG SECTION TITLE THAT WRAPS ONTO A SECOND LINE" in md2
    assert "This body paragraph immediately follows" in md2


def test_algorithm_blocks_tolerate_standalone_input_output_preamble(tmp_path: Path) -> None:
    pdf = tmp_path / "algo_io.pdf"
    with fitz.open() as doc:
        p = doc.new_page(width=612, height=792)
        p.insert_text((50, 100), "Algorithm 1: Example", fontsize=10, fontname="Times-Bold")
        p.insert_text((50, 130), "Input: Dataset D", fontsize=10)
        p.insert_text((50, 160), "Output: Result R", fontsize=10)
        for i, stmt in enumerate(["Sample Element", "While Running", "Update State", "Return Result"], start=1):
            y = 190 + (i - 1) * 30
            p.insert_text((50, y), str(i), fontsize=7)
            p.insert_text((65, y), stmt, fontsize=10, fontname="Times-Bold")
        for k in range(6):
            p.insert_text((50, 350 + k * 14), "Regular body text line establishing the paragraph font size.", fontsize=10)
        doc.save(pdf)
    out = tmp_path / "algo_out" / "paper.md"
    assert pdf_to_markdown.main(["--pdf", str(pdf), "--out", str(out), "--images", "off", "--tables", "off"]) == 0
    md = out.read_text(encoding="utf-8")
    assert not any(
        line.startswith("##") and any(f" {i} " in line for i in range(1, 5))
        for line in md.splitlines()
    )


def test_compact_table_stops_before_numeric_section_and_single_letter_appendix() -> None:
    caption = fitz.Rect(108.0, 200.0, 480.0, 212.0)
    search_clip = fitz.Rect(26.0, 218.0, 586.0, 500.0)
    table_clip = fitz.Rect(108.0, 220.0, 480.0, 285.0)
    base_rows = [
        (fitz.Rect(110.0, 225.0, 200.0, 232.0), 7.0, "Model"),
        (fitz.Rect(300.0, 225.0, 360.0, 232.0), 7.0, "Score"),
        (fitz.Rect(110.0, 240.0, 200.0, 247.0), 7.0, "Baseline"),
        (fitz.Rect(300.0, 240.0, 360.0, 247.0), 7.0, "84.2"),
        (fitz.Rect(110.0, 255.0, 200.0, 262.0), 7.0, "Ours"),
        (fitz.Rect(300.0, 255.0, 360.0, 262.0), 7.0, "91.5"),
    ]
    for heading_parts in [
        [(fitz.Rect(108.0, 294.0, 128.0, 305.0), 11.0, "3.2"), (fitz.Rect(136.0, 294.0, 320.0, 305.0), 11.0, "EXPERIMENTS")],
        [(fitz.Rect(108.0, 294.0, 120.0, 305.0), 11.0, "A"), (fitz.Rect(130.0, 294.0, 250.0, 305.0), 11.0, "APPENDIX")],
    ]:
        expanded = expand_table_clip_to_text_bounds(
            table_clip, search_clip, caption, base_rows + heading_parts, "below",
        )
        assert expanded.y1 < 292.0


def test_trim_figure_top_equation_number_fragment_supports_single_equation_row() -> None:
    clip = fitz.Rect(100.0, 509.5, 511.1, 654.5)
    eq_body = (fitz.Rect(220.0, 501.0, 380.0, 508.5), 10.0, "y = Wx + b")
    eq_num = (fitz.Rect(492.4, 501.6, 504.0, 511.5), 10.0, "(1)")
    top_art = fitz.Rect(120.0, 516.0, 460.0, 620.0)
    # 独立单个面板编号无公式主体仍不裁切
    assert trim_figure_top_equation_number_fragment(clip, [eq_num], [top_art]) == clip
    # 有同行左侧公式主体时正常裁切单条公式残角
    trimmed = trim_figure_top_equation_number_fragment(clip, [eq_body, eq_num], [top_art])
    assert trimmed.contains(top_art)
    assert (trimmed & eq_num[0]).is_empty


def test_embedded_source_caption_panels_supports_1x2_side_by_side_layout() -> None:
    with fitz.open() as doc:
        page = doc.new_page(width=612, height=792)
        for frame, label in [
            (fitz.Rect(108, 110, 302, 389), "Source Document"),
            (fitz.Rect(307, 110, 501, 389), "Parsed Result"),
        ]:
            page.draw_rect(frame, color=(0.5, 0.5, 0.5), width=0.8)
            page.insert_text((frame.x0 - 2, frame.y0 + 5), label, fontsize=9)
        page.insert_text((123, 303), "Figure 1. Nested source example.", fontsize=6.5)
        page.insert_text((108, 420), "Figure 2: Host side-by-side comparison.", fontsize=10)
        expected = [(item.ident, item.page) for item in expected_captions_from_index(build_caption_index(doc))]
        assert expected == [("2", 1)]
