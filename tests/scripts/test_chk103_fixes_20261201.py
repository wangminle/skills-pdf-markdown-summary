# -*- coding: utf-8 -*-
"""CHK-103：按 CHK-101 复审清单修复的缺陷回归（BUG-248～BUG-272）。

覆盖范围：
- 双栏页 text_blocks 因只按 y0 排序而整块丢失；
- 页眉固定位置纯数字页码漏检、镜像配对跨侧误删；
- Extended Data / Supplementary 题注无法内联；
- figure_contexts 把题注当正文提及、罗马数字缺字母守卫、缺附录编号；
- 输出路径互撞校验误拦合法共享目录；
- b+bi 相邻样式产生 4～5 连星号导致整段样式被丢弃；
- 整项加粗的列表标记退化为普通段落；
- 顶层 H1 标题未转义字面 Markdown；
- 评测器 tier-1 零 IoU 强制配对；
- 混正文指标缺水平重叠校验；
- 索引/GT 的 ident 空白归一；
- 索引缺 occurrence 导致跨页续标错配；
- Holdout 清单缺哈希仍返回成功；
- 日志重复配置的句柄与 JSONL 状态泄漏；
- layout-only 导出写入转换报告；
- 三位数父列表项的子项被渲染成代码块；
- Golden 复用未核对输入 PDF 内容。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import fitz
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = PROJECT_ROOT / "skills" / "pdf-markdown-summary" / "scripts"
EVAL_DIR = PROJECT_ROOT / "tests" / "eval"
for _path in (SCRIPTS_DIR, EVAL_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import core.pdf_to_markdown as markdown_entry  # noqa: E402
import lib.caption_detection as caption_detection  # noqa: E402
import lib.extraction_logger as extraction_logger  # noqa: E402
import lib.figure_contexts as figure_contexts  # noqa: E402
import lib.markdown as markdown_lib  # noqa: E402
import lib.output as output_lib  # noqa: E402
import lib.text_extract as text_extract  # noqa: E402
from lib.layout_model import build_text_blocks  # noqa: E402
from lib.models import (  # noqa: E402
    AttachmentRecord,
    EnhancedTextUnit,
    GatheredParagraph,
    GatheredText,
)


def _unit(x0: float, y0: float, column: int, text: str = "body line") -> EnhancedTextUnit:
    return EnhancedTextUnit(
        bbox=fitz.Rect(x0, y0, x0 + 240, y0 + 11),
        text=text,
        page=0,
        font_name="Helv",
        font_size=10.0,
        font_weight="regular",
        font_flags=0,
        color=(0, 0, 0),
        text_type="paragraph",
        confidence=0.9,
        column=column,
        indent=x0,
        block_idx=0,
        line_idx=0,
    )


# ---------------------------------------------------------------------------
# BUG-248：双栏页 text_blocks 整块丢失
# ---------------------------------------------------------------------------

def test_build_text_blocks_groups_each_column_separately() -> None:
    """左右栏行 y0 交错时，按 y0 单键排序会让每组只剩 1 行而被丢弃。"""
    units = []
    for row in range(3):
        units.append(_unit(50, 10 + row * 13, 0, f"left {row}"))
        units.append(_unit(320, 10 + row * 13, 1, f"right {row}"))

    blocks = build_text_blocks({0: units}, 12.0)
    assert len(blocks[0]) == 2
    assert sorted(len(block.units) for block in blocks[0]) == [3, 3]
    assert [block.column for block in blocks[0]] == [0, 1]


# ---------------------------------------------------------------------------
# BUG-249：页眉固定位置纯数字页码
# ---------------------------------------------------------------------------

def _number_block(page: int, text: str, x_center: float, y_center: float) -> dict:
    return {
        "page": page,
        "text": text,
        "bbox": (x_center - 8, y_center - 5, x_center + 8, y_center + 5),
        "page_width": 600.0,
        "page_height": 800.0,
        "lines": [{"bbox": (x_center - 8, y_center - 5, x_center + 8, y_center + 5),
                   "spans": [{"text": text}]}],
    }


def test_repeated_header_page_numbers_are_detected() -> None:
    """页眉固定位置、与页序固定偏移的纯数字必须算页码。"""
    blocks = [_number_block(page, str(page), 540.0, 20.0) for page in range(1, 5)]
    assert text_extract._find_page_number_blocks(blocks) == {0, 1, 2, 3}


def test_alternating_header_footer_numbers_are_still_confirmed() -> None:
    """同侧镜像与极贴边(<=5%)顶底交替页码确认，非极贴边跨顶/底孤立数字不得误删。"""
    same_side_header = [
        _number_block(1, "1", 52.0, 20.0),
        _number_block(2, "2", 548.0, 20.0),
    ]
    assert text_extract._find_page_number_blocks(same_side_header) == {0, 1}

    extreme_edge_cross = [
        _number_block(1, "1", 52.0, 20.0),
        _number_block(2, "2", 548.0, 780.0),
    ]
    assert text_extract._find_page_number_blocks(extreme_edge_cross) == {0, 1}

    inner_margin_cross = [
        _number_block(1, "1", 52.0, 68.0),   # depth = 8.5% -> depth_bucket = 2
        _number_block(2, "2", 548.0, 732.0),  # depth = 8.5% -> depth_bucket = 2
    ]
    assert text_extract._find_page_number_blocks(inner_margin_cross) == set()


# ---------------------------------------------------------------------------
# BUG-250：Extended Data / Supplementary 题注无法内联
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "kind,text,ident",
    [
        ("figure", "Extended Data Figure 3: Cell atlas", "3"),
        ("figure", "Supplementary Figure 2. Validation", "S2"),
        ("figure", "Figure A1 shows the pipeline", "A1"),
        ("table", "Supplementary Table 4 | Results", "S4"),
        ("table", "Extended Data Table 1: Cohort", "1"),
    ],
)
def test_asset_kind_matches_extended_and_supplementary(kind: str, text: str, ident: str) -> None:
    assert markdown_entry._asset_kind_matches_text(kind, text)
    assert markdown_entry._caption_ident_for_kind(kind, text) == ident


def test_asset_kind_does_not_match_plural_word() -> None:
    assert not markdown_entry._asset_kind_matches_text("figure", "Figures 3 and 4 show")
    assert not markdown_entry._asset_kind_matches_text("table", "Tables 1 and 2 list")


def test_layout_caption_pattern_accepts_prefixes_and_cjk_without_space() -> None:
    from lib.layout_model import classify_text_types

    units = {
        0: [
            _unit(50, 10, -1, "Supplementary Figure 1: overview"),
            _unit(50, 30, -1, "图1 系统结构"),
            _unit(50, 50, -1, "普通正文段落。"),
        ]
    }
    classify_text_types(units, typical_font_size=10.0, typical_font_name="Helv", page_width=600.0)
    types = [unit.text_type for unit in units[0]]
    assert types[0] == "caption_figure"
    assert types[1] == "caption_figure"
    assert types[2] == "paragraph"


# ---------------------------------------------------------------------------
# BUG-251：figure_contexts 自匹配与正则
# ---------------------------------------------------------------------------

def _para(page: int, text: str, para_type: str = "paragraph") -> GatheredParagraph:
    return GatheredParagraph(
        page=page,
        text=text,
        bbox=(40.0, 40.0, 500.0, 60.0),
        is_heading=False,
        para_type=para_type,
    )


def _record(kind: str, ident: str, page: int) -> AttachmentRecord:
    return AttachmentRecord(kind=kind, ident=ident, page=page, caption=f"{kind} {ident}", out_path="")


def test_figure_contexts_skip_caption_and_guard_roman(tmp_path: Path) -> None:
    gathered = GatheredText(
        version="1.1",
        is_dual_column=False,
        headers_removed=[],
        footers_removed=[],
        paragraphs=[
            _para(1, "Figure 1. Overview of the proposed system.", "caption"),
            _para(2, "As discussed in Figure in the appendix and Table in the note, results vary."),
            _para(3, "Figure A1 shows the detailed pipeline."),
        ],
    )
    records = [_record("figure", "1", 1), _record("figure", "I", 1), _record("figure", "A1", 3)]
    contexts = {
        ctx.ident: ctx
        for ctx in figure_contexts.build_figure_contexts(
            "unused.pdf", records, gathered_text=gathered
        )
    }
    assert contexts["1"].all_mentions == []
    assert contexts["I"].all_mentions == []
    assert len(contexts["A1"].all_mentions) == 1


# ---------------------------------------------------------------------------
# BUG-252：输出路径互撞校验
# ---------------------------------------------------------------------------

def test_validate_output_targets_allows_shared_directory(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    checks = [
        (str(out_dir), True, "输出目录"),
        (str(out_dir), True, "文本目录"),
        (str(out_dir / "paper.txt"), False, "输出文本"),
    ]
    assert output_lib.validate_output_targets(checks) == []


def test_validate_output_targets_still_rejects_file_collision(tmp_path: Path) -> None:
    target = tmp_path / "out" / "paper.txt"
    problems = output_lib.validate_output_targets(
        [(str(target), False, "Markdown"), (str(target), False, "纯文本")]
    )
    assert problems and "同一路径" in problems[0]


# ---------------------------------------------------------------------------
# BUG-253：b+bi 连续星号保真
# ---------------------------------------------------------------------------

def test_adjacent_bold_and_bold_italic_spans_keep_styling() -> None:
    spans = [
        {"text": "Bold", "flags": 16},
        {"text": "ItalicBold", "flags": 16 | 2},
        {"text": " tail", "flags": 0},
    ]
    rich = text_extract.format_spans_as_markdown(spans)
    assert "****" not in rich
    assert text_extract.strip_inline_markdown(rich) == "BoldItalicBold tail"


# ---------------------------------------------------------------------------
# BUG-254：整项加粗的列表与 H1 转义
# ---------------------------------------------------------------------------

def test_styled_list_marker_is_moved_outside_bold() -> None:
    block = markdown_lib.MarkdownBlock(
        type="list",
        text="(a) first\n1. second",
        rich_text="**(a) first**\n**1. second**",
    )
    rendered = markdown_lib.render_block(block)
    lines = [line for line in rendered.splitlines() if line.strip()]
    assert lines[0] == "- (a) **first**"
    assert lines[1] == "1. **second**"


def test_render_markdown_escapes_h1_title_literals() -> None:
    document = markdown_lib.MarkdownDocument(title="A *starred* [link] title", source_pdf="x.pdf")
    rendered = markdown_lib.render_markdown(document)
    first = rendered.splitlines()[0]
    assert first.startswith("# ")
    assert "\\*starred\\*" in first
    assert "\\[link" in first


def test_dash_number_list_item_is_not_treated_as_negative_number() -> None:
    assert text_extract._looks_like_list_item("- 10% improvement", allow_single_non_unicode=True)
    assert not text_extract._looks_like_list_item("-0.69", allow_single_non_unicode=True)


# ---------------------------------------------------------------------------
# BUG-255：评测器配对与指标口径
# ---------------------------------------------------------------------------

def test_tier1_pairing_requires_positive_iou() -> None:
    import keys

    gt = keys.normalize_gt_asset("doc", {
        "kind": "figure", "ident": "1", "caption_page": 2,
        "content_bboxes": [[0, 0, 10, 10]],
    })
    pred = keys.normalize_prediction("doc", {
        "type": "figure", "id": "2", "page": 2,
        "content_bboxes": [[500, 500, 510, 510]],
    })
    assert keys._candidate_score(gt, pred) is None


def test_body_line_count_requires_horizontal_overlap() -> None:
    import metrics
    from metrics import BBox

    pred = [BBox(0, 0, 100, 100)]
    # 同一高度、但完全在右栏的行不应算作框内正文
    assert metrics._count_body_lines(pred, [], [BBox(300, 10, 400, 20)]) == 0
    assert metrics._count_body_lines(pred, [], [BBox(10, 10, 90, 20)]) == 1


def test_ident_whitespace_is_normalised_for_gt_and_predictions() -> None:
    import keys

    gt = keys.normalize_gt_asset("doc", {
        "kind": "figure", "ident": "S 1", "caption_page": 1,
        "content_bboxes": [[0, 0, 10, 10]],
    })
    pred = keys.normalize_prediction("doc", {
        "type": "figure", "id": "S1", "page": 1,
        "content_bboxes": [[0, 0, 10, 10]],
    })
    assert gt["key"] == pred["key"]


# ---------------------------------------------------------------------------
# BUG-256：索引缺 occurrence
# ---------------------------------------------------------------------------

def test_index_records_carry_occurrence_for_cross_page_continuation(tmp_path: Path) -> None:
    records = [
        _record("table", "2", 1),
        _record("table", "2", 2),
        _record("figure", "1", 1),
    ]
    records[0].final_bbox = [0, 0, 10, 10]
    records[1].final_bbox = [0, 0, 10, 10]
    records[2].final_bbox = [0, 0, 10, 10]
    index_path = tmp_path / "index.json"
    output_lib.write_index_json(records, str(index_path))

    data = json.loads(index_path.read_text(encoding="utf-8"))
    entries = list(data.get("figures") or []) + list(data.get("tables") or [])
    occurrences = {(e["type"], e["id"], e["page"]): e["occurrence"] for e in entries}
    assert occurrences[("table", "2", 1)] == 1
    assert occurrences[("table", "2", 2)] == 2
    assert occurrences[("figure", "1", 1)] == 1


# ---------------------------------------------------------------------------
# BUG-257：Holdout 清单缺哈希
# ---------------------------------------------------------------------------

def test_fetch_holdout_check_fails_without_hash(tmp_path: Path) -> None:
    import fetch_holdout

    root = tmp_path / "holdout"
    (root / "doc").mkdir(parents=True)
    (root / "doc" / "paper.pdf").write_bytes(b"%PDF-1.4\n")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "documents": [{"id": "doc", "file": "paper.pdf", "url": "https://example.com/paper.pdf"}]
    }), encoding="utf-8")

    assert fetch_holdout.main(["--check", "--manifest", str(manifest), "--root", str(root)]) == 1


# ---------------------------------------------------------------------------
# BUG-258：日志重复配置
# ---------------------------------------------------------------------------

def test_reconfigure_logging_closes_and_resets_jsonl(tmp_path: Path) -> None:
    first = tmp_path / "first.jsonl"
    extraction_logger.configure_logging(log_jsonl=str(first))
    assert extraction_logger._JSONL_FILE == first
    extraction_logger.configure_logging(log_jsonl=None)
    assert extraction_logger._JSONL_FILE is None
    assert extraction_logger._EVENTS == []


# ---------------------------------------------------------------------------
# BUG-259：正文引用正则大小写口径
# ---------------------------------------------------------------------------

def test_reference_context_matches_lowercase_appendix_ids() -> None:
    assert caption_detection.is_likely_reference_context("Table a1, we report the results.")
    assert caption_detection.is_likely_reference_context("Table b2 appendix lists the settings.")


# ---------------------------------------------------------------------------
# BUG-260：layout-only 导出写入转换报告
# ---------------------------------------------------------------------------

def _make_simple_pdf(path: Path, *, with_figure: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with fitz.open() as doc:
        page = doc.new_page(width=595, height=842)
        for line_no in range(6):
            page.insert_text((60, 80 + line_no * 18), f"Sample body line number {line_no}", fontsize=10)
        if with_figure:
            page.draw_rect(fitz.Rect(80, 220, 500, 420), color=(0, 0, 0), width=1.5)
            page.insert_text((80, 440), "Figure 1: A rectangle used as a figure.", fontsize=10)
        doc.save(path)
    return path


def test_layout_only_export_reports_layout_json(tmp_path: Path) -> None:
    pdf = _make_simple_pdf(tmp_path / "paper.pdf")
    assert markdown_entry.main([
        "--pdf", str(pdf),
        "--out", str(tmp_path / "paper.md"),
        "--images", "off",
        "--tables", "off",
        "--layout-model-detail", "summary",
    ]) == 0

    report = json.loads((tmp_path / "text" / "conversion_report.json").read_text(encoding="utf-8"))
    layout_path = Path(report["assets"]["layout_model_json"])
    assert layout_path.is_file()
    assert layout_path.name == "layout_model.json"
    assert report["status"] != "failed"


# ---------------------------------------------------------------------------
# BUG-261：摘要复用必须校验图片与纯文本
# ---------------------------------------------------------------------------

def test_summarize_reuse_rejects_missing_images_and_foreign_text(tmp_path: Path) -> None:
    import core.summarize_pdf as summarize_entry

    pdf_dir = tmp_path / "pdf"
    pdf = _make_simple_pdf(pdf_dir / "paper.pdf", with_figure=True)
    out_dir = tmp_path / "out"
    text_path = tmp_path / "text" / "paper.txt"

    assert summarize_entry.main([
        "--pdf", str(pdf), "--out-dir", str(out_dir), "--text-path", str(text_path),
    ]) == 0

    index_path = out_dir / "index.json"
    index_data = json.loads(index_path.read_text(encoding="utf-8"))
    items = index_data.get("items") or []
    assert items, "figure fixture must export at least one asset so missing-image reuse is actually tested"
    asset = out_dir / (items[0].get("current_file") or items[0].get("file"))
    assert asset.exists(), asset
    asset.unlink()
    assert summarize_entry.main([
        "--pdf", str(pdf), "--out-dir", str(out_dir),
        "--text-path", str(text_path), "--reuse-existing",
    ]) == 1

    text_path.write_text("内容来自另一篇完全不同的论文。\n", encoding="utf-8")
    assert summarize_entry.main([
        "--pdf", str(pdf), "--out-dir", str(out_dir),
        "--text-path", str(text_path), "--reuse-existing",
    ]) == 1

# BUG-242：三位数父项（"100. "）的正文列是 5 格，子项缩进 4 格会被当成代码块
def test_three_digit_parent_list_keeps_children_as_list() -> None:
    from lib.markdown import MarkdownBlock, MarkdownDocument, render_markdown
    from markdown_it import MarkdownIt

    document = MarkdownDocument(
        title="input",
        source_pdf="input.pdf",
        blocks=[
            MarkdownBlock(type="list", text="100. First stage",
                          meta={"bbox": [60, 100, 300, 120], "column": -1}),
            MarkdownBlock(type="list", text="(a) First prerequisite\n(b) Second prerequisite",
                          meta={"bbox": [80, 120, 300, 140], "column": -1}),
            MarkdownBlock(type="list", text="101. Second stage",
                          meta={"bbox": [60, 140, 300, 160], "column": -1}),
        ],
    )
    markdown = render_markdown(document)
    tokens = MarkdownIt().parse(markdown)
    assert not any(token.type == "code_block" for token in tokens), markdown
    assert markdown.count("First prerequisite") == 1


# BUG-246：Golden 复用必须核对输入 PDF 的实际内容
def test_golden_reuse_requires_matching_pdf_hash(tmp_path: Path) -> None:
    import test_extraction_golden as golden

    payload = {
        "skills_scripts_sha256": "code-abc",
        "pdf_sha256": "pdf-hash-1",
        "render_environment": golden.render_environment(),
    }
    (tmp_path / golden.FINGERPRINT_FILENAME).write_text(
        json.dumps(payload), encoding="utf-8"
    )
    assert golden._read_code_fingerprint(tmp_path, "pdf-hash-1") == "code-abc"
    assert golden._read_code_fingerprint(tmp_path, "pdf-hash-2") is None

    payload.pop("pdf_sha256")
    (tmp_path / golden.FINGERPRINT_FILENAME).write_text(
        json.dumps(payload), encoding="utf-8"
    )
    assert golden._read_code_fingerprint(tmp_path, "pdf-hash-1") is None


# CHK-106 / ADJ-019：带括注的正文交叉引用不能再当作题注候选
def test_parenthetical_body_citation_is_not_a_caption() -> None:
    from lib.caption_detection import is_likely_reference_context

    assert is_likely_reference_context(
        "Fig. 6 (middle) shows the behaviors of ResNets. Also similar to the ImageNet cases."
    )
    assert is_likely_reference_context("Figure 2 (a) shows the pipeline of our method.")
    assert not is_likely_reference_context(
        "Figure 6. Training on CIFAR-10. Dashed lines denote training error."
    )
    assert not is_likely_reference_context("Figure 6 (a) Residual block.")


# CHK-106 / ADJ-017：不等宽双栏（左栏约 47% 页宽、右栏约 36%）两层都要判双栏
def test_unequal_two_column_layout_is_detected() -> None:
    from types import SimpleNamespace

    from lib.layout_model import detect_columns
    from lib.text_extract import detect_dual_column_from_blocks

    page_width = 612.0
    units = []
    for index in range(24):
        y = 120 + index * 13
        units.append(SimpleNamespace(
            text_type="paragraph",
            bbox=fitz.Rect(54, y, 54 + 287.6, y + 12),
            font_size=10.0,
            column=-1,
        ))
        units.append(SimpleNamespace(
            text_type="paragraph",
            bbox=fitz.Rect(359.2, y, 359.2 + 220.3, y + 12),
            font_size=10.0,
            column=-1,
        ))
    columns, gap, _ = detect_columns({0: units}, page_width, dual_confirmed=True)
    assert columns == 2
    assert gap > 0

    with fitz.open() as document:
        page = document.new_page(width=page_width, height=792)
        page.insert_text((54, 70), "Unequal Two Column Paper", fontsize=16,
                         fontname="Times-Bold")
        page.insert_text(
            (54, 92),
            "A full width abstract line long enough to count as wide body text in the detector.",
            fontsize=10, fontname="Times-Roman",
        )
        for index in range(24):
            y = 120 + index * 13
            page.insert_text(
                (54, y),
                "Left column sentence discussing the method details of this paper.",
                fontsize=10, fontname="Times-Roman",
            )
            page.insert_text(
                (359.2, y),
                "Right column reports results of the benchmark suite.",
                fontsize=10, fontname="Times-Roman",
            )
        blocks = []
        for block in page.get_text("dict")["blocks"]:
            block = dict(block)
            block["page_index"] = 0
            block["page_width"] = page_width
            block["page_height"] = 792.0
            blocks.append(block)
    assert detect_dual_column_from_blocks(blocks, page_width)


# CHK-106 / ADJ-018：题注下方的表格靠横线证据判方向，不再吞掉下方图
def test_table_below_caption_uses_rules_for_direction(tmp_path: Path) -> None:
    pdf = tmp_path / "ruled-table.pdf"
    with fitz.open() as document:
        page = document.new_page(width=612, height=792)
        page.insert_text((72, 60), "A Report", fontsize=16, fontname="Times-Bold")
        for y in range(90, 270, 20):
            page.draw_line((72, y), (540, y), color=(0, 0, 0), width=1)
        for x in (80, 220, 360, 470):
            page.draw_line((x, 90), (x, 250), color=(0, 0, 0), width=1)
        for index, y in enumerate(range(110, 250, 20)):
            for x, text in ((84, f"Row {index}"), (224, "12.3"),
                            (364, "45.6"), (474, f"{78.9 + index:.1f}")):
                page.insert_text((x, y + 10), text, fontsize=9,
                                 fontname="Times-Roman")
        page.insert_text((72, 276), "Table 1: Ablation results on the benchmark dataset.",
                         fontsize=10, fontname="Times-Roman")
        # 题注下方是通栏正文：不应该被当成表格内容
        for index in range(8):
            page.insert_text(
                (72, 300 + index * 16),
                "Ordinary running prose below the table fills the full text width of the page.",
                fontsize=10, fontname="Times-Roman",
            )
        document.save(pdf)

    from core.pdf_to_markdown import main as convert

    out_md = tmp_path / "out" / "paper.md"
    assert convert(["--pdf", str(pdf), "--out", str(out_md), "--tables", "auto"]) == 0
    items = json.loads(
        (out_md.parent / "images" / "index.json").read_text(encoding="utf-8")
    )["items"]
    tables = [item for item in items if item["type"] == "table"]
    assert len(tables) == 1
    assert tables[0]["final_bbox"][3] <= 276.0, tables[0]["final_bbox"]


def test_cut_body_row_does_not_widen_table_right_edge() -> None:
    """远端 y 收边切断正文行后，右边界不能停在该行右端（Gemini 表 12）。"""
    from lib.table_refine import tighten_table_right_after_cut_row

    clip = fitz.Rect(57.8, 511.8, 537.8, 734.3)
    pre_trim = fitz.Rect(35.5, 484.5, 541.7, 734.3)
    text_lines = [
        (fitz.Rect(62.4, 476.9, 532.9, 487.8), 10.9, "in 0/3 cases ... and g"),
        (fitz.Rect(233.1, 536.9, 515.7, 547.8), 10.9, "Model response"),
    ]
    objects = [fitz.Rect(73.8, 513.3, 521.5, 513.3)]

    tightened = tighten_table_right_after_cut_row(
        clip, pre_trim, text_lines, objects, pad=4.8,
    )
    assert abs(tightened.x1 - 526.3) < 0.15, tightened

    # 给 scale/pad_px 时右缘对齐渲染像素栅格：内容最后一列像素 + pad 像素
    # + 半像素。521.5pt 是像素 2173（300dpi），加 20px pad 后右缘 2193.5px
    # = 526.44pt；否则整点取整会把 pad 的最后一列切掉（少 1px 的截图）。
    pixel_aligned = tighten_table_right_after_cut_row(
        clip, pre_trim, text_lines, objects,
        pad=4.8, scale=300 / 72.0, pad_px=20,
    )
    assert abs(pixel_aligned.x1 - 526.44) < 0.02, pixel_aligned

    # 没有跨在裁剪边上的正文行时保持原框（正常表格已是内容 + pad）。
    untouched = tighten_table_right_after_cut_row(
        clip, fitz.Rect(35.5, 500.0, 541.7, 734.3), text_lines, objects, pad=4.8,
    )
    assert untouched == clip


def test_top_edge_cut_line_suppresses_table_text_mask() -> None:
    """上边缘切在正文行中间时不能遮文字，否则 autocrop 失去左右边界证据。"""
    from lib.table_refine import top_edge_cuts_body_line

    clip = fitz.Rect(26.0, 484.46, 569.28, 735.41)
    body_cut = (fitz.Rect(62.4, 476.9, 532.9, 487.8), 10.9, "in 0/3 cases ...")
    header = (fitz.Rect(79.8, 517.8, 111.3, 528.7), 10.9, "Model")
    assert top_edge_cuts_body_line(clip, [body_cut, header]) is True

    # 上边缘落在行间（没有切断正文行）时保持遮罩。
    assert top_edge_cuts_body_line(fitz.Rect(26.0, 511.8, 569.28, 735.41), [body_cut, header]) is False

    # 窄行是窄表/栏内文字，不能据此关掉遮罩。
    narrow = (fitz.Rect(233.1, 476.9, 300.0, 487.8), 10.9, "short cell")
    assert top_edge_cuts_body_line(clip, [narrow]) is False
