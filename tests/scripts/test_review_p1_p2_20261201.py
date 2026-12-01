# -*- coding: utf-8 -*-
"""CHK-104：复审检出的 P1/P2 假修、回归与遗漏。

覆盖：连字符分隔线转义、列表标记误拆、题注全链、并排双栏图、
连星号 CommonMark 渲染、pipeline 状态只降不升、正文引用、评测器文档键、
摘要入口源路径校验。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import fitz
import pytest
from markdown_it import MarkdownIt

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = PROJECT_ROOT / "skills" / "pdf-markdown-summary" / "scripts"
EVAL_DIR = PROJECT_ROOT / "tests" / "eval"
for _path in (SCRIPTS_DIR, EVAL_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import core.pdf_to_markdown as markdown_entry  # noqa: E402
import lib.caption_detection as caption_detection  # noqa: E402
import lib.clip_limit as clip_module  # noqa: E402
import lib.figure_contexts as figure_contexts  # noqa: E402
import lib.markdown as markdown_lib  # noqa: E402
import lib.text_extract as text_extract  # noqa: E402
from lib.layout_model import classify_text_types  # noqa: E402
from lib.models import (  # noqa: E402
    AttachmentRecord,
    DocumentLayoutModel,
    EnhancedTextUnit,
    GatheredParagraph,
    GatheredText,
)


def _html(markdown: str) -> str:
    return MarkdownIt("commonmark").render(markdown)


def _unit(text: str, x0: float = 50.0, y0: float = 10.0) -> EnhancedTextUnit:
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
        column=-1,
        indent=x0,
        block_idx=0,
        line_idx=0,
    )


# ---------------------------------------------------------------------------
# BUG-240：独占一行的 --- 转义不得凭空多出一个连字符
# ---------------------------------------------------------------------------

def test_thematic_break_escape_keeps_three_hyphens() -> None:
    rendered = markdown_lib._escape_paragraph_line_starts("---")
    assert rendered == "\\---"
    assert _html(rendered).strip() == "<p>---</p>"


# ---------------------------------------------------------------------------
# BUG-254：列表标记抽出不得拆小数/缩写，且要支持部分加粗
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "source, forbidden",
    [
        ("**3.14**", "3. **14**"),
        ("**e.g. foo**", "e. **g."),
    ],
)
def test_styled_list_marker_does_not_split_decimals_or_abbreviations(
    source: str, forbidden: str,
) -> None:
    assert markdown_lib._normalize_styled_list_marker(source) == source
    assert forbidden not in markdown_lib._normalize_styled_list_marker(source)


def test_partial_bold_numbered_list_stays_a_list() -> None:
    block = markdown_lib.MarkdownBlock(
        type="list",
        text="1. Overview: We propose a method.\n(a) First: details",
        rich_text="**1. Overview:** We propose a method.\n**(a) First:** details",
    )
    rendered = markdown_lib.render_block(block)
    lines = [line for line in rendered.splitlines() if line.strip()]
    assert lines[0].startswith("1. ")
    assert "Overview" in lines[0]
    assert "We propose a method." in lines[0]
    assert lines[1].startswith("- (a)") or lines[1].startswith("(a)")
    html = _html(rendered)
    assert "<ol>" in html or "<li>" in html
    assert "<p>**1." not in html


def test_bold_bullet_list_item_is_normalized() -> None:
    assert markdown_lib._normalize_styled_list_marker("**- item**") == "- **item**"


# ---------------------------------------------------------------------------
# BUG-250：Extended Data / Fig.1 / 附图 全链可内联；正文不被题注误杀
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "kind,text",
    [
        ("figure", "Extended Data Fig. 1: Overview"),
        ("table", "Extended Data Table 1: Results"),
        ("figure", "Supplementary Fig. 1: Ablation"),
        ("figure", "附图1：系统架构"),
        ("figure", "Fig.1: Compact caption"),
    ],
)
def test_extended_and_compact_captions_are_inlineable(kind: str, text: str) -> None:
    assert caption_detection.is_explicit_caption_format(text)
    assert markdown_entry._asset_kind_matches_text(kind, text)
    ident = markdown_entry._caption_ident_for_kind(kind, text)
    assert ident
    block = SimpleNamespace(type="paragraph", text=text, page=1)
    assert markdown_entry._block_is_caption_for_asset(
        block, {"type": kind, "id": ident, "page": 1},
    )


@pytest.mark.parametrize(
    "text,not_type",
    [
        ("表明模型在基准上显著提升", "caption_table"),
        ("图中展示了关键模块", "caption_figure"),
        ("Tabular data processing is used throughout.", "caption_table"),
        ("Figures show consistent gains across tasks.", "caption_figure"),
    ],
)
def test_layout_caption_pattern_does_not_eat_body_prose(text: str, not_type: str) -> None:
    units = {0: [_unit(text)]}
    classify_text_types(units, typical_font_size=10.0, typical_font_name="Helv", page_width=600.0)
    assert units[0][0].text_type != not_type
    assert units[0][0].text_type == "paragraph"


def test_layout_caption_pattern_keeps_cjk_figure_and_table() -> None:
    units = {
        0: [
            _unit("附图1：系统架构", y0=10),
            _unit("表1 实验结果", y0=30),
            _unit("图1 网络结构", y0=50),
        ]
    }
    classify_text_types(units, typical_font_size=10.0, typical_font_name="Helv", page_width=600.0)
    assert units[0][0].text_type == "caption_figure"
    assert units[0][1].text_type == "caption_table"
    assert units[0][2].text_type == "caption_figure"


# ---------------------------------------------------------------------------
# BUG-236：同高度并排双栏图不得被 union 成全页宽
# ---------------------------------------------------------------------------

def test_side_by_side_column_figures_are_not_unioned_to_full_width() -> None:
    page = fitz.Rect(0, 0, 612, 792)
    left_fig = fitz.Rect(50, 100, 280, 250)
    right_fig = fitz.Rect(330, 100, 560, 250)
    units = [
        SimpleNamespace(bbox=fitz.Rect(54, 90, 302, 100), column=0, text="L",
                        text_type="paragraph", font_size=10.0)
        for _ in range(6)
    ] + [
        SimpleNamespace(bbox=fitz.Rect(321, 90, 557, 100), column=1, text="R",
                        text_type="paragraph", font_size=10.0)
        for _ in range(6)
    ]
    model = DocumentLayoutModel(
        page_size=(612.0, 792.0), num_columns=2, margin_left=40.0, margin_right=572.0,
        margin_top=0.0, margin_bottom=792.0, column_gap=25.0, typical_font_size=10.0,
        typical_line_height=12.0, typical_line_gap=2.0,
        text_units={0: units}, text_blocks={0: []}, vacant_regions={0: []},
    )
    refined = clip_module.refine_clip_x_range(
        fitz.Rect(40, 90, 572, 260),
        fitz.Rect(54, 260, 200, 274),
        "below",
        [left_fig, right_fig],
        [],
        page,
        layout_model=model,
        page_num=0,
        x_margin=26.0,
    )
    assert refined.x1 <= 322, refined
    assert refined.x0 <= 54, refined


def test_clip_x_range_tolerates_missing_margins() -> None:
    page = fitz.Rect(0, 0, 612, 792)
    units = [
        SimpleNamespace(bbox=fitz.Rect(54, 90, 302, 100), column=0, text="L",
                        text_type="paragraph", font_size=10.0)
        for _ in range(6)
    ] + [
        SimpleNamespace(bbox=fitz.Rect(321, 90, 557, 100), column=1, text="R",
                        text_type="paragraph", font_size=10.0)
        for _ in range(6)
    ]
    model = DocumentLayoutModel(
        page_size=(612.0, 792.0), num_columns=2, margin_left=None, margin_right=None,
        margin_top=0.0, margin_bottom=792.0, column_gap=25.0, typical_font_size=10.0,
        typical_line_height=12.0, typical_line_gap=2.0,
        text_units={0: units}, text_blocks={0: []}, vacant_regions={0: []},
    )
    refined = clip_module.refine_clip_x_range(
        fitz.Rect(20, 330, 330, 450), fitz.Rect(54, 462, 240, 474), "below",
        [fitz.Rect(54, 330, 292, 450)], [], page, layout_model=model, page_num=0, x_margin=26.0,
    )
    assert refined.width > 0, refined


# ---------------------------------------------------------------------------
# BUG-253：相邻 b+bi+i 不得向正文注入字面星号
# ---------------------------------------------------------------------------

def _visible_commonmark_text(markdown: str) -> str:
    texts: list[str] = []
    for token in MarkdownIt("commonmark").parse(markdown):
        stack = list(token.children or [])
        while stack:
            child = stack.pop(0)
            if child.children:
                stack[0:0] = child.children
            if child.type in ("text", "text_special"):
                texts.append(child.content)
    return "".join(texts)


def test_adjacent_bold_bolditalic_italic_renders_without_literal_stars() -> None:
    spans = [
        {"text": "foo", "flags": 16},
        {"text": "bar", "flags": 16 | 2},
        {"text": "baz", "flags": 2},
    ]
    rich = text_extract.format_spans_as_markdown(spans)
    assert "****" not in rich
    assert text_extract.strip_inline_markdown(rich) == "foobarbaz"
    html = _html(rich)
    assert "***bar***" not in html
    assert "foo" in html and "bar" in html and "baz" in html
    assert html.count("<strong>") >= 1
    assert html.count("<em>") >= 1
    # BUG-280：分隔相邻星号 run 不得把 U+200B 写进 CommonMark 正文。
    visible = _visible_commonmark_text(rich)
    assert "\u200b" not in rich
    assert "\u200b" not in visible
    assert "*" not in visible
    assert visible == "foobarbaz"
    rendered = markdown_lib.render_markdown(markdown_lib.MarkdownDocument(
        title="Paper",
        source_pdf="paper.pdf",
        blocks=[markdown_lib.MarkdownBlock(type="paragraph", text="foobarbaz", rich_text=rich)],
    ))
    rendered_visible = _visible_commonmark_text(rendered)
    assert "\u200b" not in rendered
    assert rendered_visible.endswith("foobarbaz")
    assert "*" not in rendered_visible


def test_zero_width_space_between_style_runs_does_not_reach_html() -> None:
    """PDF 在样式交界处插入的 U+200B 不得混进 Markdown/HTML 正文。"""
    lines = [{
        "spans": [
            {"text": "foo\u200b", "flags": 16},
            {"text": "\u200bbar", "flags": 2},
        ]
    }]
    rich = text_extract.rich_text_from_lines(lines)
    plain = text_extract.plain_text_from_lines(lines)
    assert "\u200b" not in rich
    assert "\u200b" not in plain
    assert plain == "foobar"

    rendered = markdown_lib.render_markdown(markdown_lib.MarkdownDocument(
        title="Paper",
        source_pdf="paper.pdf",
        blocks=[markdown_lib.MarkdownBlock(type="paragraph", text=plain, rich_text=rich)],
    ))
    assert "\u200b" not in rendered
    html = MarkdownIt("commonmark").render(rendered)
    assert "\u200b" not in html
    assert "foobar" in _visible_commonmark_text(rendered)


# ---------------------------------------------------------------------------
# BUG-259：大小写正则与正文引用
# ---------------------------------------------------------------------------

def test_lowercase_table_a1_period_is_reference_context() -> None:
    assert caption_detection.is_likely_reference_context(
        "Table A1. We report the results."
    )
    assert caption_detection.is_likely_reference_context(
        "Figure S2. Also, we compare baselines."
    )


# ---------------------------------------------------------------------------
# BUG-255：评测器文档键空格归一贯穿 PDF 查找
# ---------------------------------------------------------------------------

def test_eval_lines_provider_finds_pdf_whose_stem_has_spaces(tmp_path: Path) -> None:
    import run_eval as eval_mod

    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    pdf_path = pdf_dir / "Qwen3 Omni Technical Report.pdf"
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "Hello evaluation source text.", fontsize=12)
        doc.save(pdf_path)

    provider = eval_mod.make_lines_provider(pdf_dir)
    try:
        lines = provider("Qwen3 Omni Technical Report", 1)
        assert lines is not None
        assert len(lines) >= 1
        assert not getattr(provider, "missing_sources", set())
    finally:
        provider.missing_sources.clear()  # type: ignore[attr-defined]


def test_eval_load_gt_normalizes_document_id_spaces(tmp_path: Path) -> None:
    import run_eval as eval_mod

    gt_dir = tmp_path / "Qwen3 Omni Technical Report"
    gt_dir.mkdir()
    (gt_dir / "gt.json").write_text(
        json.dumps({"document_id": "Qwen3 Omni Technical Report", "assets": []}),
        encoding="utf-8",
    )
    records = eval_mod.load_gt(gt_dir / "gt.json")
    assert records == []
    # 文件存在且 document_id 含空格时，归一化后的键应能对上 pdf_map
    data = json.loads((gt_dir / "gt.json").read_text(encoding="utf-8"))
    assert eval_mod._doc_key(data["document_id"]) == "Qwen3_Omni_Technical_Report"


# ---------------------------------------------------------------------------
# BUG-154：摘要复用不得把源 PDF 当纯文本
# ---------------------------------------------------------------------------

def test_summarize_reuse_rejects_text_path_that_is_source_pdf(tmp_path: Path) -> None:
    import core.summarize_pdf as summarize_entry

    pdf = tmp_path / "paper.pdf"
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "Reusable summary source document text.", fontsize=12)
        page.insert_text((72, 400), "Figure 1: A drawn rectangle used as a figure.", fontsize=10)
        page.draw_rect(fitz.Rect(80, 120, 500, 360), color=(0, 0, 0), width=1.5)
        doc.save(pdf)
    out_dir = tmp_path / "images"
    text_path = tmp_path / "paper.txt"
    assert summarize_entry.main([
        "--pdf", str(pdf), "--out-dir", str(out_dir), "--text-path", str(text_path),
    ]) == 0
    rc = summarize_entry.main([
        "--pdf", str(pdf), "--out-dir", str(out_dir),
        "--text-path", str(pdf), "--reuse-existing",
    ])
    assert rc != 0


def test_summarize_reuse_rejects_unreadable_text(tmp_path: Path) -> None:
    import core.summarize_pdf as summarize_entry

    pdf = tmp_path / "paper.pdf"
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "Another reusable summary source document.", fontsize=12)
        doc.save(pdf)
    out_dir = tmp_path / "images"
    text_path = tmp_path / "paper.txt"
    assert summarize_entry.main([
        "--pdf", str(pdf), "--out-dir", str(out_dir), "--text-path", str(text_path),
    ]) == 0
    from unittest.mock import patch

    real_open = open

    def _open(path, *args, **kwargs):
        if os.path.abspath(str(path)) == os.path.abspath(str(text_path)):
            raise OSError("permission denied")
        return real_open(path, *args, **kwargs)

    with patch("builtins.open", _open):
        rc = summarize_entry.main([
            "--pdf", str(pdf), "--out-dir", str(out_dir),
            "--text-path", str(text_path), "--reuse-existing",
        ])
    assert rc != 0


# ---------------------------------------------------------------------------
# BUG-251：figure_contexts 词边界与题注页过滤
# ---------------------------------------------------------------------------

def test_figure_contexts_ignore_config_and_caption_page_window() -> None:
    gathered = GatheredText(
        version="1.1",
        is_dual_column=False,
        headers_removed=[],
        footers_removed=[],
        paragraphs=[
            GatheredParagraph(
                page=1, text="Figure 1. Overview of the system.",
                bbox=(40.0, 40.0, 500.0, 60.0), is_heading=False, para_type="caption",
            ),
            GatheredParagraph(
                page=1, text="The config 1 file is not a figure mention.",
                bbox=(40.0, 80.0, 500.0, 100.0), is_heading=False, para_type="paragraph",
            ),
        ],
    )
    records = [AttachmentRecord(kind="figure", ident="1", page=1, caption="Figure 1", out_path="")]
    contexts = figure_contexts.build_figure_contexts(
        "unused.pdf", records, gathered_text=gathered,
    )
    assert contexts[0].all_mentions == []
    assert "config 1" not in (contexts[0].caption_page_text_window or "")


# ---------------------------------------------------------------------------
# BUG-242：同块 99. / 100. 取最宽标记
# ---------------------------------------------------------------------------

def test_list_marker_width_uses_widest_item_in_block() -> None:
    width = markdown_lib._list_marker_width("99. first\n100. second")
    assert width >= 5


def test_title_newlines_are_flattened() -> None:
    document = markdown_lib.MarkdownDocument(
        title="Line one\nLine two",
        source_pdf="input.pdf",
        blocks=[],
    )
    rendered = markdown_lib.render_markdown(document)
    assert "\n# " not in rendered.split("\n", 1)[-1] or rendered.splitlines()[0].startswith("# ")
    assert rendered.splitlines()[0] == "# Line one Line two"


# ---------------------------------------------------------------------------
# BUG-238：环境变量 0 / false 关闭变更检查
# ---------------------------------------------------------------------------

def test_env_flag_treats_zero_as_false() -> None:
    from lib import pdf_backend

    assert pdf_backend._env_flag("PDF_SKILL_CACHE_MUTATION_CHECK") is False
    old = os.environ.get("PDF_SKILL_CACHE_MUTATION_CHECK")
    try:
        os.environ["PDF_SKILL_CACHE_MUTATION_CHECK"] = "0"
        assert pdf_backend._env_flag("PDF_SKILL_CACHE_MUTATION_CHECK") is False
        os.environ["PDF_SKILL_CACHE_MUTATION_CHECK"] = "false"
        assert pdf_backend._env_flag("PDF_SKILL_CACHE_MUTATION_CHECK") is False
        os.environ["PDF_SKILL_CACHE_MUTATION_CHECK"] = "1"
        assert pdf_backend._env_flag("PDF_SKILL_CACHE_MUTATION_CHECK") is True
    finally:
        if old is None:
            os.environ.pop("PDF_SKILL_CACHE_MUTATION_CHECK", None)
        else:
            os.environ["PDF_SKILL_CACHE_MUTATION_CHECK"] = old


# ---------------------------------------------------------------------------
# BUG-269：56%～67% 通栏块在双栏页应切断栏带
# ---------------------------------------------------------------------------

def test_mid_width_spanning_block_is_full_width() -> None:
    column, full_width = text_extract.classify_block_column(
        (40, 10, 400, 24), 600, is_dual_column=True, split_x=300.0,
    )
    assert (column, full_width) == (-1, True)


# ---------------------------------------------------------------------------
# keys.py：current_file 优先于 file
# ---------------------------------------------------------------------------

def test_normalize_prediction_prefers_current_file(tmp_path: Path) -> None:
    from keys import normalize_prediction

    (tmp_path / "new.png").write_bytes(b"png")
    raw = {"kind": "figure", "id": "1", "page": 1, "file": "missing.png", "current_file": "new.png",
           "final_bbox": [1, 2, 3, 4]}
    pred = normalize_prediction("doc", raw, base_dir=tmp_path)
    assert pred["has_bbox"] is True


# ---------------------------------------------------------------------------
# BUG-268：数字脚注折行不是章节标题；1 Introduction 仍中止
# ---------------------------------------------------------------------------

def test_wrapped_digit_footnote_is_kept_but_section_heading_is_not() -> None:
    from lib.table_refine import _table_note_rects

    clip = fitz.Rect(114.0, 60.0, 498.0, 200.0)

    def _lines(*texts, y0=202.0, step=10.0):
        lines = []
        y = y0
        for text in texts:
            lines.append((fitz.Rect(114.0, y, 400.0, y + 9.0), 9.0, text))
            y += step
        return lines

    notes = _table_note_rects(clip, _lines(
        "1 Grouped with table caption and table",
        "footnote continued onto this second line of the note.",
        "and a third wrap line still belonging to the footnote.",
    ))
    assert len(notes) == 3

    heading = _table_note_rects(clip, _lines(
        "1 Introduction",
        "Body paragraph line one that follows the heading.",
        "Body paragraph line two that must not be swallowed.",
    ))
    assert heading == []


# ---------------------------------------------------------------------------
# BUG-262：连字符断词后多行题注仍覆盖首行
# ---------------------------------------------------------------------------

def test_candidate_covers_ignores_hyphenation() -> None:
    from lib.assess import ExpectedCaption, _candidate_covers
    from lib.models import CaptionCandidate

    def _cand(text: str, y1: float) -> CaptionCandidate:
        return CaptionCandidate(
            rect=fitz.Rect(50, 100, 400, y1),
            text=text,
            number="1",
            kind="figure",
            page=0,
            block_idx=0,
            line_idx=0,
            spans=[],
            block={},
        )

    fuller = ExpectedCaption(
        kind="figure", ident="1", page=1,
        text="Figure 1. Trans- former architecture overview",
        score=80.0,
        candidate=_cand("Figure 1. Trans- former architecture overview", 130),
    )
    shorter = ExpectedCaption(
        kind="figure", ident="1", page=1,
        text="Figure 1. Trans-",
        score=50.0,
        candidate=_cand("Figure 1. Trans-", 112),
    )
    assert _candidate_covers(fuller, shorter) is True


def test_expand_table_clip_trims_partially_clipped_body_prefix() -> None:
    """正文只有一部分进入裁剪框时也必须剔除，不能因 row.y0 在框外而跳过。"""
    from lib.table_refine import expand_table_clip_to_text_bounds

    clip = fitz.Rect(68.9, 491.8, 526.4, 734.3)
    caption = fitz.Rect(62.0, 741.4, 366.9, 752.9)
    lines = [
        (fitz.Rect(61.46, 490.46, 317.31, 501.37), 10.9,
         "1/3 cases (remaining 2/3 are within 3 seconds close)."),
        (fitz.Rect(79.80, 517.80, 111.26, 528.71), 10.9, "Model"),
        (fitz.Rect(197.57, 517.80, 221.18, 528.71), 10.9, "Trial"),
        (fitz.Rect(233.14, 517.80, 312.32, 528.71), 10.9, "Model response"),
        (fitz.Rect(79.80, 540.00, 170.00, 551.00), 10.9, "Gemini 1.5 Pro"),
        (fitz.Rect(197.57, 540.00, 221.18, 551.00), 10.9, "1"),
    ]
    refined = expand_table_clip_to_text_bounds(clip, clip, caption, lines, "above")
    assert refined.y0 > 510.0
    assert refined.y0 < 517.8
    assert refined.y1 == clip.y1


# ---------------------------------------------------------------------------
# 二轮复审全部剩余 P1/P2 回归用例（2026-12-01）
# ---------------------------------------------------------------------------

def test_plain_trailing_star_before_bold_does_not_insert_comment_separator() -> None:
    """BUG-253：纯文本末尾字面 '*' 已转义，紧接粗体时不得误插 HTML 注释分隔符。"""
    rich = text_extract.format_spans_as_markdown([
        {"text": "foo*", "flags": 0},
        {"text": "bold", "flags": 16},
    ])
    assert "<!--" not in rich
    assert rich == "foo\\***bold**"
    assert text_extract.strip_inline_markdown(rich) == "foo*bold"


def test_left_narrow_right_wide_dual_column_and_59pct_width_detected() -> None:
    """BUG-269：左窄右宽（27%+57%）与 0.59 页宽行（无 0.58~0.60 死区）均须判双栏。"""
    blocks = []
    for row in range(8):
        y = 120.0 + row * 16.0
        blocks.append({
            "page": 1, "page_width": 600.0, "page_height": 800.0,
            "bbox": (36.0, y, 198.0, y + 11.0),
            "lines": [{"bbox": (36.0, y, 198.0, y + 11.0),
                       "spans": [{"text": f"Left col line {row} content", "size": 10.0}]}],
        })
        blocks.append({
            "page": 1, "page_width": 600.0, "page_height": 800.0,
            "bbox": (222.0, y, 564.0, y + 11.0),
            "lines": [{"bbox": (222.0, y, 564.0, y + 11.0),
                       "spans": [{"text": f"Right wider column body line {row} with enough text", "size": 10.0}]}],
        })
    assert text_extract.detect_dual_column_from_blocks(blocks, 600.0) is True

    # 59% 左宽 + 27% 右窄（原 0.58~0.60 死区）
    blocks_59 = []
    for row in range(8):
        y = 120.0 + row * 16.0
        blocks_59.append({
            "page": 1, "page_width": 600.0, "page_height": 800.0,
            "bbox": (36.0, y, 390.0, y + 11.0),  # width = 354 = 0.59 * 600
            "lines": [{"bbox": (36.0, y, 390.0, y + 11.0),
                       "spans": [{"text": f"Wide left column line {row} with fifty nine percent width", "size": 10.0}]}],
        })
        blocks_59.append({
            "page": 1, "page_width": 600.0, "page_height": 800.0,
            "bbox": (414.0, y, 576.0, y + 11.0),
            "lines": [{"bbox": (414.0, y, 576.0, y + 11.0),
                       "spans": [{"text": f"Right narrow col {row}", "size": 10.0}]}],
        })
    assert text_extract.detect_dual_column_from_blocks(blocks_59, 600.0) is True


def test_text_extract_caption_prefix_and_figure_contexts_plurals() -> None:
    """BUG-250/251：text_extract 识别全部扩展题注前缀；figure_contexts 支持复数且不误拆 Figures1。"""
    for txt in (
        "Extended Data Fig. 1: Overview",
        "Extended Data Table 1: Cohort",
        "Extended Data Tab. 2: Metrics",
        "Supplementary Fig. 3: Ablation",
        "Supplementary Tab. 4: Details",
    ):
        assert text_extract._looks_like_caption_block(txt) is True

    paragraphs = [
        GatheredParagraph(page=1, text="See Figures 1 and Figs. 1, also Tables 2 and Tabs. 2.", bbox=(50, 100, 500, 120), is_heading=False, para_type="paragraph"),
        GatheredParagraph(page=1, text="Weird token Figures1 and Tables2 should not trigger S1 or S2.", bbox=(50, 130, 500, 150), is_heading=False, para_type="paragraph"),
        GatheredParagraph(page=2, text="Extended Data Fig. 1: Real caption text", bbox=(50, 200, 500, 220), is_heading=False, para_type="caption"),
    ]
    gathered = GatheredText(
        version="1.1",
        is_dual_column=False,
        headers_removed=[],
        footers_removed=[],
        paragraphs=paragraphs,
    )
    records = [
        AttachmentRecord(kind="figure", ident="1", page=2, caption="Extended Data Fig. 1: Real caption text", out_path="f1.png"),
        AttachmentRecord(kind="figure", ident="S1", page=2, caption="Supplementary Figure 1: Sup", out_path="fs1.png"),
        AttachmentRecord(kind="table", ident="2", page=2, caption="Table 2: Res", out_path="t2.png"),
        AttachmentRecord(kind="table", ident="S2", page=2, caption="Supplementary Table 2: Sup", out_path="ts2.png"),
    ]
    ctxs = {
        f"{c.kind}:{c.ident}": c
        for c in figure_contexts.build_figure_contexts("unused.pdf", records, gathered_text=gathered)
    }
    assert len(ctxs["figure:1"].all_mentions) == 2
    assert len(ctxs["figure:S1"].all_mentions) == 0
    assert len(ctxs["table:2"].all_mentions) == 2
    assert len(ctxs["table:S2"].all_mentions) == 0


def test_single_column_thin_rule_table_not_halved_by_strategy2() -> None:
    """BUG-236：单栏跨中线细线表格（height < 1.5pt）配左对齐短题注不得被策略 2 拦腰切半。"""
    page_rect = fitz.Rect(0, 0, 600, 800)
    clip = fitz.Rect(40, 110, 560, 230)
    caption = fitz.Rect(60, 90, 210, 104)
    thin_rule = fitz.Rect(60, 120, 540, 120.8)  # height = 0.8pt
    lines = [
        (fitz.Rect(60, 130, 220, 142), 10.0, "Left cell label"),
        (fitz.Rect(380, 130, 540, 142), 10.0, "Right cell value"),
    ]
    refined = clip_module.refine_clip_x_range(
        clip, caption, "below",
        image_rects=[], vector_rects=[thin_rule], page_rect=page_rect,
        layout_model=None, page_num=0, text_lines=lines,
    )
    assert refined.x1 >= 500.0


def test_seen_counts_not_polluted_when_caption_merge_returns_none(tmp_path: Path) -> None:
    """BUG-259：前页跨行正文引用返回 None 跳过后，后页真实 Figure 1 不得被吞。"""
    from lib.extract_figures import extract_figures

    pdf = tmp_path / "citation_before_real.pdf"
    with fitz.open() as doc:
        p1 = doc.new_page(width=600, height=800)
        p1.insert_text((72, 120), "Figure 1 shows", fontsize=10)
        p1.insert_text((72, 133), "that the pipeline works across pages.", fontsize=10)
        p2 = doc.new_page(width=600, height=800)
        p2.draw_rect(fitz.Rect(100, 100, 480, 260), color=(0, 0, 0), fill=(0.8, 0.8, 0.8))
        p2.insert_text((100, 280), "Figure 1: Real architecture diagram.", fontsize=10)
        doc.save(pdf)

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    records = extract_figures(
        str(pdf), str(out_dir), dpi=72, smart_caption_detection=False,
    )
    assert len(records) == 1
    assert records[0].page == 2
    assert records[0].ident == "1"


def test_pipeline_applied_false_never_upgrades_rejected_status(monkeypatch, tmp_path: Path) -> None:
    """BUG-270：applied=False 三个分支均不得把 STATUS_REJECTED 升格为 review_required。"""
    import lib.pipeline as pipeline_mod
    import lib.refiners as refiners_pkg
    from lib.assets import AssetCandidate, PairingResult
    from lib.quality import STATUS_REJECTED, STATUS_REVIEW_REQUIRED, QualityAssessment
    from lib.refiners.base import RefinementResult

    pdf = tmp_path / "p.pdf"
    with fitz.open() as d:
        d.new_page(width=600, height=800)
        d.save(pdf)

    for mode in ("low_iou", "low_cov", "non_acceptable"):
        rec = AttachmentRecord(
            kind="figure", ident="1", page=1, caption="Figure 1: Bad",
            out_path="", final_bbox=[50.0, 50.0, 250.0, 250.0],
            status=STATUS_REJECTED, review_required=True, warnings=["body_citation"],
        )
        if mode == "low_iou":
            ref_bbox, q_status = [350.0, 350.0, 550.0, 550.0], "accepted"
        elif mode == "low_cov":
            ref_bbox, q_status = [100.0, 100.0, 180.0, 180.0], "accepted"
        else:
            ref_bbox, q_status = [50.0, 50.0, 250.0, 250.0], STATUS_REVIEW_REQUIRED

        class _FakeRefiner:
            def refine(self, ctx):
                return RefinementResult(
                    bbox=ref_bbox, step_name="fake", moved=True, move_amount=10.0,
                    quality=QualityAssessment(
                        status=q_status, confidence=0.5, warnings=["fake_warn"],
                    ),
                )

        cap_cand = AssetCandidate(
            kind="figure", page=1, caption_text="Figure 1: Bad",
            caption_bbox=[50.0, 260.0, 250.0, 275.0],
            content_bboxes=[[50.0, 50.0, 250.0, 250.0]],
        )
        content_cand = AssetCandidate(
            kind="figure", page=1, content_bboxes=[[50.0, 50.0, 250.0, 250.0]],
        )
        pair = PairingResult(page=1, pairs=[(cap_cand, [content_cand])])
        monkeypatch.setattr(refiners_pkg, "FigureRefiner", lambda: _FakeRefiner())
        report = pipeline_mod.run_refinement_pipeline(
            records=[rec],
            pairing_results={1: pair},
            pdf_path=str(pdf),
            out_dir=str(tmp_path),
        )
        assert report.matched == 1
        assert report.kept_legacy == 1
        assert rec.status == STATUS_REJECTED, f"mode={mode} upgraded rejected to {rec.status}"


def test_markdown_html_comment_unclosed_fence_and_styled_abbreviations() -> None:
    """BUG-240/254：转义 HTML 注释与未闭合围栏，保留分隔符，不误拆 Dr./Fig.，支持 **1.** 与嵌套星号。"""
    assert "&lt;!-- secret -->" in markdown_lib._escape_paragraph_line_starts("<!-- secret -->")
    # has_markup=True 时保留样式分隔符，但转义普通注释
    mixed = markdown_lib._escape_paragraph_line_starts(
        "**foo**<!-- -->***bar*** <!-- user -->", has_markup=True,
    )
    assert "<!-- -->" in mixed
    assert "&lt;!-- user -->" in mixed
    # 未闭合围栏被转义，闭合围栏保留
    unclosed = markdown_lib._escape_paragraph_line_starts("```not a code block")
    assert "\\`" in unclosed
    closed = markdown_lib._escape_paragraph_line_starts("```\nx = 1\n```")
    assert closed == "```\nx = 1\n```"
    # 列表标记不误拆缩写，支持 **1.** Overview 与嵌套粗体
    assert markdown_lib._normalize_styled_list_marker("**Dr. Smith**") == "**Dr. Smith**"
    assert markdown_lib._normalize_styled_list_marker("**Fig. 1:** Overview") == "**Fig. 1:** Overview"
    assert markdown_lib._normalize_styled_list_marker("**a. first**") == "**a. first**"
    assert markdown_lib._normalize_styled_list_marker("**1.** Overview") == "1. Overview"
    assert markdown_lib._normalize_styled_list_marker("*1. First **bold** rest*") == "1. *First **bold** rest*"


def test_table_notes_multi_item_long_first_and_period_heading_guard() -> None:
    """BUG-268：多条数字脚注第 1 条折 >=5 行不断裂；1 Introduction. 与 1 Experimental setup 不误吞正文。"""
    from lib.table_refine import _table_note_rects

    clip = fitz.Rect(114.0, 60.0, 498.0, 200.0)

    def _lines(*texts, y0=202.0, step=9.5):
        return [
            (fitz.Rect(114.0, y0 + i * step, 400.0, y0 + i * step + 8.5), 8.5, t)
            for i, t in enumerate(texts)
        ]

    # 多条数字脚注：第 1 条折 5 行，第 2 条紧随其后（总高 6*9.5 = 57 <= 64）
    multi = _table_note_rects(clip, _lines(
        "1 First footnote explains the baseline configuration",
        "and continues across a second wrapped line here",
        "and a third wrapped line with extra conditions",
        "and a fourth wrapped line covering ablation details",
        "and a fifth line ending the first footnote.",
        "2 Second footnote notes the evaluation metric.",
    ))
    assert len(multi) == 6

    # 1 Introduction. + 1 行正文不误吞
    period_heading = _table_note_rects(clip, _lines(
        "1 Introduction.",
        "Body paragraph line immediately following the heading.",
    ))
    assert period_heading == []

    # 1 Experimental setup + 2 行正文不误吞
    sentence_case_heading = _table_note_rects(clip, _lines(
        "1 Experimental setup",
        "We evaluate all models on the standard benchmark suite.",
        "Training details are listed in the appendix.",
    ))
    assert sentence_case_heading == []


def test_configure_logging_preserves_external_root_handlers() -> None:
    """BUG-258：configure_logging 只清理本模块创建的 handler，不关闭外部挂载 handler。"""
    import io
    import logging
    from lib import extraction_logger

    buf = io.StringIO()
    ext_handler = logging.StreamHandler(buf)
    root = logging.getLogger()
    root.addHandler(ext_handler)
    try:
        extraction_logger.configure_logging(level="INFO", use_color=False)
        assert ext_handler in root.handlers
        root.info("external-capture-ok")
        assert "external-capture-ok" in buf.getvalue()
    finally:
        if ext_handler in root.handlers:
            root.removeHandler(ext_handler)
        ext_handler.close()


def test_fetch_holdout_handles_short_initial_pdf_header_chunks(tmp_path: Path, monkeypatch) -> None:
    """BUG-244：HTTP 首包小于 5 字节（如先到 b'%PDF'）仍正确识别 PDF 头。"""
    import fetch_holdout

    payload = b"%PDF-1.4\n%tiny\n"
    expected_sha = fetch_holdout.hashlib.sha256(payload).hexdigest()

    class _ChunkedResp:
        def __init__(self):
            self._chunks = [b"%PDF", b"-1.4\n", b"%tiny\n", b""]
        def read(self, _n=-1):
            return self._chunks.pop(0) if self._chunks else b""
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    monkeypatch.setattr(fetch_holdout.urllib.request, "urlopen", lambda req, timeout=0: _ChunkedResp())
    entry = {"id": "doc1", "file": "doc1.pdf", "url": "https://example.com/doc1.pdf", "sha256": expected_sha}
    res = fetch_holdout.download_document(entry, tmp_path)
    assert res["sha256"] == expected_sha
    assert (tmp_path / "doc1" / "doc1.pdf").read_bytes() == payload


def test_compact_two_col_table_does_not_flip_long_single_col_doc_to_dual() -> None:
    """BUG-264：5 行通栏正文 + 6 行紧凑双列表格不误判双栏，更不击穿 20 页单栏文档。"""
    blocks = []
    for p in range(1, 20):
        for r in range(8):
            y = 100.0 + r * 18.0
            blocks.append({
                "page": p, "page_width": 600.0, "page_height": 800.0,
                "bbox": (50.0, y, 550.0, y + 11.0),
                "lines": [{"bbox": (50.0, y, 550.0, y + 11.0),
                           "spans": [{"text": f"Page {p} full width prose sentence row {r} with ample words.", "size": 10.0}]}],
            })
    # 第 20 页：5 行通栏正文 + 6 行紧凑双列表格（列距 25pt <= 40pt）
    for r in range(5):
        y = 100.0 + r * 16.0
        blocks.append({
            "page": 20, "page_width": 600.0, "page_height": 800.0,
            "bbox": (50.0, y, 550.0, y + 11.0),
            "lines": [{"bbox": (50.0, y, 550.0, y + 11.0),
                       "spans": [{"text": f"Intro line {r} describing the compact table below.", "size": 10.0}]}],
        })
    for r in range(6):
        y = 220.0 + r * 16.0
        blocks.append({
            "page": 20, "page_width": 600.0, "page_height": 800.0,
            "bbox": (60.0, y, 275.0, y + 11.0),
            "lines": [{"bbox": (60.0, y, 275.0, y + 11.0),
                       "spans": [{"text": f"Metric column entry {r} name", "size": 10.0}]}],
        })
        blocks.append({
            "page": 20, "page_width": 600.0, "page_height": 800.0,
            "bbox": (300.0, y, 515.0, y + 11.0),
            "lines": [{"bbox": (300.0, y, 515.0, y + 11.0),
                       "spans": [{"text": f"Measured score value {r} result", "size": 10.0}]}],
        })
    assert text_extract.detect_dual_column_from_blocks(blocks, 600.0) is False


def test_pdf_to_markdown_validates_layout_backend_report_targets(tmp_path: Path) -> None:
    """BUG-260：启用 --layout-backend 时，--report-json 撞 layout_refinement.json 必须返回 rc=2。"""
    pdf = tmp_path / "sample.pdf"
    with fitz.open() as d:
        d.new_page(width=600, height=800).insert_text((72, 72), "Hello world", fontsize=12)
        d.save(pdf)
    asset_dir = tmp_path / "images"
    rc = markdown_entry.main([
        "--pdf", str(pdf),
        "--out", str(tmp_path / "out.md"),
        "--asset-dir", str(asset_dir),
        "--layout-backend", "pymupdf4llm",
        "--report-json", str(asset_dir / "layout_refinement.json"),
    ])
    assert rc == 2
