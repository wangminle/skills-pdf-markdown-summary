#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Commit 12+: Table 提取主循环

从 extract_pdf_assets.py 抽离的 Table 提取逻辑。

V0.4.0 更新：集成完整的 Phase A/B/C/D 文本裁切与验收逻辑

这个模块提供 extract_tables() 函数，用于从 PDF 中提取 Table 图像。

主要处理流程：
1. 预扫描建立 Caption 索引（智能 Caption 检测）
2. 自适应参数计算（基于文档行高）
3. 全局锚点方向判定（表格通常在 caption 下方）
4. 逐页扫描 Table Caption
5. 裁剪窗口计算与精裁（Phase A/B/C/D）
6. 验收检查与回退机制
7. 渲染与保存
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .pdf_backend import PDFDocument, create_rect, managed_pdf_document

# 导入本地模块
from .models import AttachmentRecord, CaptionBlock, CaptionIndex, DocumentLayoutModel
from .idents import TABLE_LINE_RE, build_output_basename, extract_table_ident, line_text_skip_superscript, stable_debug_number
from .caption_detection import (
    build_caption_index, select_best_caption, find_all_caption_candidates,
    merge_caption_lines, is_caption_reference, is_likely_reference_context,
    collect_caption_word_forms, embedded_source_caption_panels, caption_is_in_embedded_source,
)
from .assess import (
    AssessmentInput,
    apply_assessment,
    assess_extraction,
    objects_truncated_on_far_side,
    select_index_candidate,
    text_crosses_clip_boundary,
)
from .acceptance import (
    adaptive_acceptance_thresholds,
    compute_clip_quality_metrics,
    detect_text_pollution,
    estimate_far_side_text_coverage,
    evaluate_refinement_acceptance,
    looks_like_table_text,
)
from .clip_limit import (
    limit_clip_by_neighbor_captions,
    limit_clip_by_text_blocks,
    limit_clip_for_wrapped_side_text,
    refine_clip_x_range,
    snap_clip_edges,
)
from .far_side import detect_far_side_text_evidence, trim_far_side_text_iterative
from .object_refine import merge_rects, refine_clip_by_objects
from .pixel_detect import (
    build_text_masks_px,
    detect_content_bbox_pixels,
    make_ink_probe,
)
from .table_refine import (
    expand_clip_to_nearby_table_header,
    table_remainder_is_open,
    expand_clip_to_rendered_horizontal_rule,
    expand_table_clip_to_text_bounds,
    top_edge_cuts_body_line,
    expand_clip_to_table_notes,
    expand_table_clip_to_border_rules,
    limit_table_clip_to_caption_column,
    table_spans_both_columns,
    refine_clip_to_table_band,
    restore_table_clip_width,
    restore_table_tail_after_layout_trim,
    tighten_table_right_after_cut_row,
    trim_table_clip_far_side_body,
    trim_table_far_side_section_heading,
)
from .text_trim import trim_clip_head_by_text_v2
from .extract_helpers import (
    collect_image_rects,
    collect_draw_items,
    collect_text_lines,
    estimate_document_line_metrics,
    estimate_column_peaks,
    line_density,
    DrawItem,
)
from .direction import compute_global_anchor, determine_direction, score_local_direction
from .layout_model import adjust_clip_with_layout
from .debug_visual import create_debug_stage, save_debug_visualization
from .extraction_logger import log_event
from .models import DebugStageInfo
from .output import get_unique_path

# 模块日志器
logger = logging.getLogger(__name__)

@managed_pdf_document
def extract_tables(
    pdf_path: str,
    out_dir: str,
    *,
    dpi: int = 300,
    table_clip_height: float = 520.0,
    table_margin_x: float = 26.0,
    table_caption_gap: float = 6.0,
    max_caption_chars: int = 160,
    max_caption_words: int = 12,
    autocrop: bool = True,
    autocrop_pad_px: int = 20,
    autocrop_white_threshold: int = 250,
    t_below: Optional[Iterable[str]] = None,
    t_above: Optional[Iterable[str]] = None,
    # A: text-trim options
    text_trim: bool = True,
    text_trim_width_ratio: float = 0.55,
    text_trim_font_min: float = 7.0,
    text_trim_font_max: float = 16.0,
    text_trim_gap: float = 6.0,
    adjacent_th: float = 28.0,
    # A+: far-text trim options
    far_text_th: float = 300.0,
    far_text_para_min_ratio: float = 0.30,
    far_text_trim_mode: str = "aggressive",
    far_side_min_dist: float = 50.0,
    far_side_para_min_ratio: float = 0.12,
    # B: object connectivity options
    object_pad: float = 8.0,
    object_min_area_ratio: float = 0.005,
    object_merge_gap: float = 4.0,
    # D: text-mask assisted autocrop
    autocrop_mask_text: bool = False,
    mask_font_max: float = 14.0,
    mask_width_ratio: float = 0.5,
    mask_top_frac: float = 0.6,
    # Safety
    refine_near_edge_only: bool = True,
    refine_safe: bool = True,
    autocrop_shrink_limit: float = 0.35,
    autocrop_min_height_px: int = 80,
    allow_continued: bool = True,
    no_refine_tables: Optional[List[str]] = None,
    # Smart caption detection
    smart_caption_detection: bool = True,
    debug_captions: bool = False,
    # Visual debug mode
    debug_visual: bool = False,
    # Adaptive line height
    adaptive_line_height: bool = True,
    # Layout model (V2 Architecture)
    layout_model: Optional[DocumentLayoutModel] = None,
    # Global anchor
    global_anchor_table: Optional[str] = None,
    global_anchor_table_margin: float = 0.03,
    # 渲染硬失败收集（I/O 级错误，区别于质量存疑）；传入列表时逐个追加，
    # 由调用方（extract_pdf_assets.main_modular）汇总为非零退出码。
    render_failures: Optional[List[Dict[str, Any]]] = None,
    _doc: Optional[PDFDocument] = None,
) -> List[AttachmentRecord]:
    """
    从 PDF 中提取 Table 图像。

    这是一个复杂的函数，包含多个阶段的处理：
    1. 预扫描建立 Caption 索引（智能 Caption 检测）
    2. 自适应参数计算（基于文档行高）
    3. 全局锚点方向判定（表格通常在 caption 下方）
    4. 逐页扫描 Table Caption
    5. 裁剪窗口计算与精裁（Phase A/B/C/D）
    6. 验收检查与回退机制
    7. 渲染与保存

    Args:
        pdf_path: PDF 文件路径
        out_dir: 输出目录
        dpi: 渲染分辨率
        table_clip_height: 裁剪窗口高度（pt）
        table_margin_x: 水平边距（pt）
        table_caption_gap: Caption 与表格之间的间隙（pt）
        t_below: 强制从 caption 下方取表格的 Table 列表
        t_above: 强制从 caption 上方取表格的 Table 列表
        text_trim: 是否启用文本裁切
        autocrop: 是否启用白边自动裁切（Phase D）
        ... (更多参数见函数签名)

    Returns:
        AttachmentRecord 列表，记录提取的每个 Table
    """
    # 基础实现框架
    pdf_name = os.path.basename(pdf_path)
    assert _doc is not None
    doc = _doc
    caption_word_forms = collect_caption_word_forms(doc)
    os.makedirs(out_dir, exist_ok=True)

    records: List[AttachmentRecord] = []
    seen_counts: Dict[str, int] = {}

    # 处理方向覆盖参数
    t_below_set: Set[str] = set([str(x).strip() for x in (t_below or []) if str(x).strip()])
    t_above_set: Set[str] = set([str(x).strip() for x in (t_above or []) if str(x).strip()])
    no_refine_set: Set[str] = set([str(x).strip() for x in (no_refine_tables or []) if str(x).strip()])

    # Smart Caption Detection: 预扫描建立索引
    caption_index: Optional[CaptionIndex] = None
    if smart_caption_detection:
        if debug_captions:
            print(f"\n{'='*60}")
            print(f"SMART CAPTION DETECTION ENABLED FOR TABLES")
            print(f"{'='*60}")
        caption_index = build_caption_index(
            doc,
            figure_pattern=None,  # 图题注同样是表格搜索区的边界
            table_pattern=TABLE_LINE_RE,
            debug=debug_captions,
            word_forms=caption_word_forms,
        )
        if debug_captions and caption_index:
            print(f"[CAPTION_INDEX] Built with {len(caption_index.candidates)} keys for tables")

    # Adaptive Line Height: 统计文档行高
    typical_line_h: Optional[float] = None
    if adaptive_line_height:
        line_metrics = estimate_document_line_metrics(doc, sample_pages=5, debug=debug_captions)
        typical_line_h = line_metrics['typical_line_height']

        # 自适应参数计算（表格使用不同的默认值）
        if adjacent_th == 28.0:
            adjacent_th = 2.0 * typical_line_h
        if far_text_th == 300.0:
            far_text_th = 15.0 * typical_line_h
        if text_trim_gap == 6.0:
            text_trim_gap = 0.5 * typical_line_h
        if far_side_min_dist == 50.0:
            far_side_min_dist = 3.0 * typical_line_h

    # Global Anchor: 预扫描计算全局方向（表格）
    effective_global_anchor: Optional[str] = global_anchor_table
    if global_anchor_table == 'auto' or global_anchor_table is None:
        effective_global_anchor = compute_global_anchor(
            doc, TABLE_LINE_RE,
            clip_height=table_clip_height,
            margin_x=table_margin_x,
            caption_gap=table_caption_gap,
            margin=global_anchor_table_margin,
            is_table=True,
            debug=debug_captions,
        )
        if debug_captions and effective_global_anchor:
            print(f"[GLOBAL_ANCHOR_TABLE] Computed: {effective_global_anchor}")

    scale = dpi / 72.0  # pt to px 转换比例

    # 逐页扫描
    for pno in range(len(doc)):
        page = doc[pno]
        page_rect = page.rect
        dict_data = page.get_text("dict")
        source_caption_panels = embedded_source_caption_panels(page, dict_data) if caption_index is None else []

        # 收集该页的文本行和绘图项（用于 Phase A/B）
        text_lines = collect_text_lines(dict_data)
        page_ink_probe = make_ink_probe(page, text_lines)
        draw_items = collect_draw_items(page)

        # 收集图像和矢量对象的边界框（用于 Phase B）
        image_rects: List = []
        vector_rects: List = []
        for item in draw_items:
            # 表格检测：水平/垂直线条
            if item.orient in ('H', 'V'):
                vector_rects.append(item.rect)
            elif item.orient == 'O':
                vector_rects.append(item.rect)

        # 从 dict_data 收集图像
        image_rects = collect_image_rects(dict_data, page_rect)

        # 方向判定专用：collect_draw_items 丢弃零边框线（表格横线/竖线高度为 0），
        # 但这些线正是「题注上方是表格」的最可靠证据。这里只给方向评分补一份
        # 展宽 0.6pt 的副本，不参与裁剪几何，避免改变已验收的收边结果（ADJ-018）。
        direction_vector_rects = list(vector_rects)
        try:
            for raw in page.get_drawings():
                raw_rect = raw.get("rect")
                if raw_rect is None:
                    continue
                rect = create_rect(*[float(value) for value in raw_rect])
                # 只补 collect_draw_items 丢掉的零高/零宽规则线；有面积的填充块
                # 已在 vector_rects 里，重复计入会把方向覆盖率算偏。
                if rect.width > 0 and rect.height > 0:
                    continue
                if rect.width <= 0:
                    rect.x1 = rect.x0 + 0.6
                if rect.height <= 0:
                    rect.y1 = rect.y0 + 0.6
                direction_vector_rects.append(rect)
        except Exception:
            pass

        # 查找 Table captions
        page_blocks = dict_data.get("blocks", [])
        for blk_idx, blk in enumerate(page_blocks):
            if blk.get("type", 0) != 0:
                continue

            for ln_idx, ln in enumerate(blk.get("lines", [])):
                spans = ln.get("spans", [])
                if not spans:
                    continue

                text = line_text_skip_superscript(spans)
                text_stripped = text.strip()

                match = TABLE_LINE_RE.match(text_stripped)
                if not match or caption_is_in_embedded_source(ln, source_caption_panels):
                    continue
                if is_caption_reference(text_stripped, blk, TABLE_LINE_RE):
                    continue

                # 提取 Table 编号
                ident = extract_table_ident(match)
                if not ident:
                    continue

                # ============================================================
                # 修复1: 使用 CaptionIndex 过滤正文引用
                # ============================================================
                weak_anchor = False
                caption_score = 100.0
                if caption_index is not None:
                    best_on_page, weak_anchor = select_index_candidate(
                        caption_index, 'table', ident, pno
                    )
                    if best_on_page is None:
                        if debug_captions:
                            logger.debug(f"Table {ident} p{pno+1}: skipping non-anchor caption candidate")
                        continue
                    caption_score = float(best_on_page.score)

                    line_y0 = ln.get("bbox", [0, 0, 0, 0])[1]
                    line_bbox_x0 = ln.get("bbox", [0, 0, 0, 0])[0]
                    y_dist = abs(line_y0 - best_on_page.rect.y0)
                    x_dist = abs(line_bbox_x0 - best_on_page.rect.x0)
                    if y_dist > 30 or x_dist > 50:
                        if debug_captions:
                            logger.debug(f"Table {ident} p{pno+1}: skipping non-best caption candidate (dist={y_dist:.0f}pt)")
                        continue

                # 检查是否已处理
                if ident in seen_counts and not allow_continued:
                    continue

                # ============================================================
                # 修复2: 多行 caption 合并 bbox 和文本
                # ============================================================
                caption_block = merge_caption_lines(
                    blk, ln_idx, TABLE_LINE_RE,
                    typical_line_h=typical_line_h,
                    following_blocks=page_blocks[blk_idx + 1:],
                    word_forms=caption_word_forms,
                )
                if caption_block is None:
                    if debug_captions:
                        logger.debug(f"Table {ident} p{pno+1}: skipping body-citation caption merge")
                    continue
                seen_counts[ident] = seen_counts.get(ident, 0) + 1
                is_continued = seen_counts[ident] > 1
                caption_bbox = caption_block.rect
                full_caption_text = caption_block.text

                # 构建文件名
                caption_for_name = full_caption_text[:max_caption_chars]
                basename = build_output_basename(
                    "table",
                    ident,
                    caption_for_name,
                    max_chars=max_caption_chars,
                    max_words=max_caption_words,
                )
                out_path = os.path.join(out_dir, basename + ".png")
                out_path, _ = get_unique_path(out_path)

                # ============================================================
                # 修复3: 方向判定 - 局部优先，全局锚点 tie-break
                # ============================================================
                neighbor_caption_rects = []
                table_neighbor_caption_rects = []
                if caption_index is not None:
                    for key, cands in caption_index.candidates.items():
                        for cand in cands:
                            if cand.page != pno or cand.score < 25.0:
                                continue
                            if (
                                abs(cand.rect.y0 - caption_bbox.y0) < 2.0
                                and abs(cand.rect.x0 - caption_bbox.x0) < 2.0
                            ):
                                continue
                            neighbor_caption_rects.append(cand.rect)
                            if key.startswith("table_"):
                                table_neighbor_caption_rects.append(cand.rect)

                local_evidence = score_local_direction(
                    caption_bbox, page_rect,
                    image_rects, direction_vector_rects,
                    clip_height=table_clip_height,
                    margin_x=table_margin_x,
                    caption_gap=table_caption_gap,
                    is_table=True,
                    text_lines=text_lines,
                    neighbor_caption_rects=table_neighbor_caption_rects,
                )

                direction = determine_direction(
                    caption_bbox,
                    page_rect,
                    ident,
                    global_anchor=effective_global_anchor,
                    forced_below=t_below_set,
                    forced_above=t_above_set,
                    is_table=True,
                    page_position_heuristic=True,
                    local_evidence=local_evidence,
                )

                # ================================================================
                # 计算基础裁剪窗口 (Baseline)
                # ================================================================
                x_left = page_rect.x0 + table_margin_x
                x_right = page_rect.x1 - table_margin_x

                if direction == 'below':
                    y_top = caption_bbox.y1 + table_caption_gap
                    y_bottom = min(page_rect.y1, y_top + table_clip_height)
                    search_bottom = page_rect.y1
                    search_top = y_top
                else:
                    y_bottom = caption_bbox.y0 - table_caption_gap
                    y_top = max(page_rect.y0, y_bottom - table_clip_height)
                    search_top = page_rect.y0
                    search_bottom = y_bottom

                base_clip = create_rect(x_left, y_top, x_right, y_bottom)
                table_search_clip = create_rect(x_left, search_top, x_right, search_bottom)
                try:
                    page_drawings = page.get_drawings()
                except Exception:
                    page_drawings = []
                base_clip = limit_table_clip_to_caption_column(
                    base_clip, caption_bbox, page_rect, text_lines, page_drawings,
                )
                base_clip = limit_clip_for_wrapped_side_text(
                    base_clip,
                    caption_bbox,
                    direction,
                    page_rect,
                    text_lines,
                    object_rects=image_rects + direction_vector_rects,
                )
                # 通用题注列启发式（"题注窄 ⇒ 内容与题注同栏"）只在没有
                # 更强证据时才能用，否则会把左置题注的宽表、居中题注的跨栏
                # 表切半：
                #   * 栏位限制已按证据收窄 —— 栏界已确认；
                #   * 另一栏只是本表跨栏延续的单元格 —— 这是通栏表。
                generic_column_inference_allowed = not (
                    base_clip.x0 > x_left + 1.0
                    or base_clip.x1 < x_right - 1.0
                    or table_spans_both_columns(
                        base_clip, caption_bbox, page_rect, text_lines,
                    )
                )
                table_search_clip = limit_table_clip_to_caption_column(
                    table_search_clip, caption_bbox, page_rect, text_lines, page_drawings,
                )
                table_search_clip = limit_clip_for_wrapped_side_text(
                    table_search_clip,
                    caption_bbox,
                    direction,
                    page_rect,
                    text_lines,
                    object_rects=image_rects + direction_vector_rects,
                )
                if neighbor_caption_rects:
                    base_clip = limit_clip_by_neighbor_captions(
                        base_clip,
                        caption_bbox,
                        direction,
                        neighbor_caption_rects,
                        gap=table_caption_gap,
                    )
                    table_search_clip = limit_clip_by_neighbor_captions(
                        table_search_clip,
                        caption_bbox,
                        direction,
                        neighbor_caption_rects,
                        gap=table_caption_gap,
                    )

                table_assessment_clip = create_rect(base_clip.x0, base_clip.y0, base_clip.x1, base_clip.y1)
                table_text_reference_clip = create_rect(
                    table_search_clip.x0,
                    table_search_clip.y0,
                    table_search_clip.x1,
                    table_search_clip.y1,
                )
                refine_enabled = ident not in no_refine_set

                if refine_enabled and layout_model is not None:
                    text_blocks_for_limit = [
                        block
                        for block in layout_model.text_blocks.get(pno, [])
                        if block.block_type in ['paragraph_group', 'list_group']
                        or block.block_type.startswith('title_')
                    ]
                    clip_before_text_block_limit = create_rect(
                        base_clip.x0,
                        base_clip.y0,
                        base_clip.x1,
                        base_clip.y1,
                    )
                    base_clip = limit_clip_by_text_blocks(
                        base_clip,
                        caption_bbox,
                        direction,
                        text_blocks_for_limit,
                        gap=table_caption_gap,
                    )
                    base_clip = expand_clip_to_nearby_table_header(
                        clip_before_text_block_limit,
                        base_clip,
                        text_lines,
                        caption_bbox,
                        direction,
                    )
                if refine_enabled:
                    base_clip = expand_clip_to_rendered_horizontal_rule(
                        base_clip,
                        page,
                        caption_bbox,
                        direction,
                    )

                polluted = False
                table_band_open = False
                if not refine_enabled:
                    final_clip = create_rect(
                        base_clip.x0,
                        base_clip.y0,
                        base_clip.x1,
                        base_clip.y1,
                    )
                    clip_after_A = create_rect(
                        final_clip.x0,
                        final_clip.y0,
                        final_clip.x1,
                        final_clip.y1,
                    )
                    clip_after_B = create_rect(
                        final_clip.x0,
                        final_clip.y0,
                        final_clip.x1,
                        final_clip.y1,
                    )
                    clip_after_D = create_rect(
                        final_clip.x0,
                        final_clip.y0,
                        final_clip.x1,
                        final_clip.y1,
                    )
                    table_band_changed = False
                else:
                    clip = create_rect(base_clip.x0, base_clip.y0, base_clip.x1, base_clip.y1)

                    # ================================================================
                    # Phase A: 文本裁切（表格模式：启用 skip_adjacent_sweep 保护表头）
                    # ================================================================
                    if text_trim:
                        clip = trim_clip_head_by_text_v2(
                            clip,
                            page_rect,
                            caption_bbox,
                            direction,
                            text_lines,
                            width_ratio=text_trim_width_ratio,
                            font_min=text_trim_font_min,
                            font_max=text_trim_font_max,
                            gap=text_trim_gap,
                            adjacent_th=adjacent_th,
                            far_text_th=far_text_th,
                            far_text_para_min_ratio=far_text_para_min_ratio,
                            far_text_trim_mode=far_text_trim_mode,
                            far_side_min_dist=far_side_min_dist,
                            far_side_para_min_ratio=far_side_para_min_ratio,
                            typical_line_h=typical_line_h,
                            skip_adjacent_sweep=True,
                            debug=debug_captions,
                        )

                    clip_after_A = create_rect(clip.x0, clip.y0, clip.x1, clip.y1)

                    # ================================================================
                    # Phase B: 对象对齐（表格使用不同的参数）
                    # ================================================================
                    clip = refine_clip_by_objects(
                        clip,
                        caption_bbox,
                        direction,
                        image_rects,
                        vector_rects,
                        object_pad=object_pad,
                        min_area_ratio=object_min_area_ratio,
                        merge_gap=object_merge_gap,
                        near_edge_only=refine_near_edge_only,
                        use_axis_union=True,
                        use_horizontal_union=True,
                        text_lines=text_lines,
                    )

                    # ============================================================
                    # 修复4: X 方向列感知裁剪
                    # ============================================================
                    clip = refine_clip_x_range(
                        clip,
                        caption_bbox,
                        direction,
                        image_rects,
                        vector_rects,
                        page_rect,
                        layout_model=layout_model,
                        page_num=pno,
                        x_margin=table_margin_x,
                        min_width_ratio=0.30,
                        debug=debug_captions,
                        # 上方已按证据确认栏位时，通用题注启发式不得再次把
                        # 左置题注的宽表或居中题注的跨栏表切半。
                        infer_columns=generic_column_inference_allowed,
                        text_lines=text_lines,
                    )

                    clip_after_B = create_rect(clip.x0, clip.y0, clip.x1, clip.y1)

                    # ================================================================
                    # 版式驱动裁剪（如果提供了 layout_model）
                    # ================================================================
                    if layout_model is not None:
                        clip_before_layout = create_rect(clip.x0, clip.y0, clip.x1, clip.y1)
                        clip = adjust_clip_with_layout(
                            clip,
                            caption_bbox,
                            layout_model,
                            pno,
                            direction,
                            debug=debug_captions,
                        )
                        clip = restore_table_tail_after_layout_trim(
                            clip_before_layout,
                            clip,
                            text_lines,
                            direction,
                        )

                    table_band_changed = False
                    table_band_clip, table_band_changed = refine_clip_to_table_band(
                        table_search_clip,
                        caption_bbox,
                        text_lines,
                        direction,
                        typical_line_h=typical_line_h,
                    )
                    if table_band_changed:
                        clip = create_rect(
                            clip.x0,
                            table_band_clip.y0,
                            clip.x1,
                            table_band_clip.y1,
                        )

                    # ================================================================
                    # Phase D: Autocrop（白边自动裁切）
                    # ================================================================
                    final_clip = clip

                    if autocrop:
                        try:
                            pix_for_analysis = page.get_pixmap(dpi=dpi, clip=clip)

                            mask_rects_px: Optional[List[Tuple[int, int, int, int]]] = None
                            # 上边缘切在正文行中间时不遮文字：遮掉后 autocrop
                            # 失去这条行的墨迹作左右边界，会退到横线内缘把表格
                            # 左右各切一截（Gemini 表 12，x0 57.7→69）。
                            if autocrop_mask_text and not top_edge_cuts_body_line(clip, text_lines):
                                mask_rects_px = build_text_masks_px(
                                    clip, text_lines,
                                    scale=scale,
                                    direction=direction,
                                    near_frac=mask_top_frac,
                                    width_ratio=mask_width_ratio,
                                    font_max=mask_font_max,
                                    mask_mode='auto',
                                )

                            content_bbox_px = detect_content_bbox_pixels(
                                pix_for_analysis,
                                white_threshold=autocrop_white_threshold,
                                pad=autocrop_pad_px,
                                mask_rects_px=mask_rects_px,
                            )

                            cx0_px, cy0_px, cx1_px, cy1_px = content_bbox_px
                            new_x0 = clip.x0 + cx0_px / scale
                            new_y0 = clip.y0 + cy0_px / scale
                            new_x1 = clip.x0 + cx1_px / scale
                            new_y1 = clip.y0 + cy1_px / scale

                            autocrop_clip = create_rect(new_x0, new_y0, new_x1, new_y1)

                            has_far_evidence, far_limit = detect_far_side_text_evidence(
                                clip, text_lines, direction,
                                edge_zone=40.0,
                                min_width_ratio=0.30,
                            )

                            if has_far_evidence and not table_band_changed:
                                if direction == 'below':
                                    autocrop_clip = create_rect(
                                        autocrop_clip.x0,
                                        autocrop_clip.y0,
                                        autocrop_clip.x1,
                                        min(autocrop_clip.y1, far_limit)
                                    )
                                else:
                                    autocrop_clip = create_rect(
                                        autocrop_clip.x0,
                                        max(autocrop_clip.y0, far_limit),
                                        autocrop_clip.x1,
                                        autocrop_clip.y1
                                    )

                            if not table_band_changed:
                                autocrop_clip, _ = trim_far_side_text_iterative(
                                    autocrop_clip, text_lines, direction,
                                    typical_line_h=typical_line_h,
                                )

                            autocrop_h = autocrop_clip.height
                            base_h = base_clip.height
                            min_h_px = autocrop_min_height_px / scale

                            table_band_is_valid = (
                                table_band_changed
                                and looks_like_table_text(autocrop_clip, text_lines)
                            )
                            if autocrop_h >= min_h_px and (
                                autocrop_h >= base_h * autocrop_shrink_limit
                                or table_band_is_valid
                            ):
                                final_clip = autocrop_clip
                            else:
                                # 否决原因可能是 min-height 守卫，也可能是
                                # shrink-limit 守卫（且表格带无效）；日志如实
                                # 陈述触发条件，避免打印不成立的不等式误导排查。
                                reason = "min-height" if autocrop_h < min_h_px else "shrink-limit"
                                logger.debug(
                                    f"Table {ident}: autocrop rejected "
                                    f"(h={autocrop_h:.1f}, min_h_px={min_h_px:.1f}, "
                                    f"shrink_limit_h={base_h * autocrop_shrink_limit:.1f}, "
                                    f"table_band_is_valid={table_band_is_valid}, reason={reason})"
                                )
                        except Exception as e:
                            logger.warning(f"Table {ident}: autocrop failed: {e}")

                    clip_after_D = create_rect(final_clip.x0, final_clip.y0, final_clip.x1, final_clip.y1)

                    final_clip = restore_table_clip_width(
                        final_clip,
                        base_clip,
                        table_band_changed=table_band_changed,
                        text_lines=text_lines,
                    )
                    final_clip = expand_table_clip_to_text_bounds(
                        final_clip,
                        table_text_reference_clip,
                        caption_bbox,
                        text_lines,
                        direction,
                        layout_text_blocks=layout_model.text_blocks.get(pno, []) if layout_model is not None else None,
                    )
                    # 尾注先恢复、再让后续 trim 收边：反过来的话回扩会绕开
                    # far_side_body / 章节标题清理，被 trim 判为正文的内容
                    # 会在最后一步重新进框（trim_table_clip_far_side_body
                    # 已共用尾注判别，故这里先扩是安全的）。
                    if refine_enabled:
                        final_clip = expand_clip_to_table_notes(
                            final_clip, text_lines, caption_bbox
                        )
                    final_clip = trim_table_clip_far_side_body(
                        final_clip,
                        caption_bbox,
                        text_lines,
                        direction,
                    )
                    final_clip = expand_clip_to_nearby_table_header(
                        create_rect(
                            final_clip.x0,
                            min(final_clip.y0, caption_bbox.y0),
                            final_clip.x1,
                            final_clip.y1,
                        ),
                        final_clip,
                        text_lines,
                        caption_bbox,
                        direction,
                    )

                    if layout_model is not None:
                        final_clip = trim_table_far_side_section_heading(
                            final_clip,
                            caption_bbox,
                            direction,
                            layout_model.text_blocks.get(pno, []),
                            text_lines,
                            typical_line_h=typical_line_h,
                        )

                if refine_enabled:
                    # 尾注已在上方各 trim 之前恢复；此处只补外框线。
                    # 文字收边会把表格外框线留在 clip 外（Qwen T6/T17 底线、
                    # Kimi T5 顶线实测差 0.1-3.6pt），触发 object_truncation/
                    # table_band_open 告警且截图缺边。距离 <=4pt 的横线并回，
                    # 但不得切开紧邻的文字行（Qwen T6/T17 底线下方即脚注首行）。
                    final_clip = expand_table_clip_to_border_rules(
                        final_clip, page, text_lines
                    )
                    # 远端 y 收边切断正文行时，该行在 x 方向撑出的余量随 y 裁除
                    # 一并收回；否则右边界会停在正文行右端而不是表格外缘
                    # （Gemini 表 12，ADJ-021 同族正文污染）。
                    if direction == 'above':
                        final_clip = tighten_table_right_after_cut_row(
                            final_clip,
                            clip_after_D,
                            text_lines,
                            list(image_rects) + list(direction_vector_rects),
                            pad=autocrop_pad_px / scale,
                            scale=scale,
                            pad_px=autocrop_pad_px,
                        )

                def save_current_debug(
                    *,
                    rejected_reason: str = "",
                ) -> List[str]:
                    if not debug_visual:
                        return []

                    stages: List[DebugStageInfo] = [
                        create_debug_stage('baseline', base_clip),
                        create_debug_stage('phase_a', clip_after_A),
                        create_debug_stage('phase_b', clip_after_B),
                        create_debug_stage('phase_d', clip_after_D),
                        create_debug_stage(
                            'rejected' if rejected_reason else 'final',
                            final_clip,
                            rejected_reason or None,
                        ),
                    ]
                    try:
                        fig_no = stable_debug_number(ident)
                    except (TypeError, ValueError):
                        fig_no = 0

                    return save_debug_visualization(
                        page,
                        out_dir,
                        fig_no,
                        pno + 1,
                        stages=stages,
                        caption_rect=caption_bbox,
                        kind='table',
                        layout_model=layout_model,
                        file_suffix='rejected' if rejected_reason else 'stages',
                    ) or []

                # ================================================================
                # 修复6: 增强验收检查
                # ================================================================
                if refine_safe and refine_enabled:
                    far_cov = estimate_far_side_text_coverage(
                        base_clip,
                        text_lines,
                        direction,
                        text_trim_width_ratio=text_trim_width_ratio,
                        font_min=text_trim_font_min,
                        font_max=text_trim_font_max,
                    )
                    thresholds = adaptive_acceptance_thresholds(
                        base_clip.height,
                        is_table=True,
                        far_cov=far_cov,
                    )

                    base_metrics = compute_clip_quality_metrics(
                        page, base_clip, image_rects, vector_rects, dpi=72,
                    )
                    final_metrics = compute_clip_quality_metrics(
                        page, final_clip, image_rects, vector_rects, dpi=72,
                    )
                    table_like_refined = looks_like_table_text(final_clip, text_lines)
                    accepted, hard_reject, fallback_reason = evaluate_refinement_acceptance(
                        final_clip,
                        base_clip,
                        thresholds,
                        final_metrics=final_metrics,
                        base_metrics=base_metrics,
                        page_width=page_rect.width,
                        allow_low_ratio_keep=table_like_refined,
                    )
                    polluted, pollution_reason = detect_text_pollution(final_clip, text_lines)

                    if accepted:
                        if polluted and not table_like_refined:
                            logger.info(f"Table {ident}: polluted clip kept for review ({pollution_reason})")
                            log_event(
                                "refine_rejected",
                                pdf=pdf_name,
                                page=pno + 1,
                                kind="table",
                                id=ident,
                                stage="final",
                                message=pollution_reason,
                                reason=pollution_reason,
                            )
                            save_current_debug(rejected_reason=pollution_reason)

                    if not accepted:
                        if table_like_refined and not hard_reject:
                            logger.info(f"Table {ident}: keeping low-ratio table-like refined clip ({fallback_reason})")
                            log_event(
                                "refine_kept_low_ratio",
                                pdf=pdf_name,
                                page=pno + 1,
                                kind="table",
                                id=ident,
                                stage="acceptance",
                                message=f"keeping low-ratio table-like refined clip ({fallback_reason})",
                                reason=fallback_reason,
                            )
                        else:
                            logger.info(f"Table {ident}: refined clip rejected ({fallback_reason}), falling back")
                            log_event(
                                "refine_fallback",
                                pdf=pdf_name,
                                page=pno + 1,
                                kind="table",
                                id=ident,
                                stage="acceptance",
                                message=f"refined clip rejected ({fallback_reason}), falling back",
                                reason=fallback_reason,
                                height_ratio=final_clip.height / max(1.0, base_clip.height),
                                area_ratio=(final_clip.width * final_clip.height) / max(1.0, base_clip.width * base_clip.height),
                            )

                            fallback_clip = None
                            fallback_stage = ""
                            for stage_name, candidate in (
                                ("phase_d", clip_after_D),
                                ("phase_b", clip_after_B),
                                ("phase_a", clip_after_A),
                                ("baseline", base_clip),
                            ):
                                candidate_polluted, _ = detect_text_pollution(candidate, text_lines)
                                if candidate_polluted and not looks_like_table_text(candidate, text_lines):
                                    continue
                                if (
                                    stage_name == "baseline"
                                    or candidate.height >= base_clip.height * thresholds.height_ratio
                                    or looks_like_table_text(candidate, text_lines)
                                ):
                                    fallback_clip = candidate
                                    fallback_stage = stage_name
                                    break

                            if fallback_clip is None:
                                fallback_clip = base_clip
                                fallback_stage = "baseline"

                            final_clip = fallback_clip
                            logger.debug(f"Table {ident}: using {fallback_stage} clip")
                            log_event(
                                "refine_fallback_selected",
                                pdf=pdf_name,
                                page=pno + 1,
                                kind="table",
                                id=ident,
                                stage=fallback_stage,
                                message=f"using {fallback_stage} clip after refinement rejection",
                            )

                            polluted, pollution_reason = detect_text_pollution(final_clip, text_lines)
                            if polluted and not looks_like_table_text(final_clip, text_lines):
                                logger.info(f"Table {ident}: polluted fallback clip kept for review ({pollution_reason})")
                                log_event(
                                    "refine_rejected",
                                    pdf=pdf_name,
                                    page=pno + 1,
                                    kind="table",
                                    id=ident,
                                    stage=fallback_stage,
                                    message=pollution_reason,
                                    reason=pollution_reason,
                                )
                                save_current_debug(rejected_reason=pollution_reason)

                # ================================================================
                # Debug 可视化（如果启用）
                # ================================================================
                debug_artifacts: List[str] = []
                if debug_visual:
                    try:
                        debug_artifacts = save_current_debug()
                    except Exception as e:
                        logger.debug(f"Failed to save debug visualization for Table {ident}: {e}")

                # ================================================================
                # 渲染与保存
                # ================================================================
                try:
                    from .output import save_pixmap_clean

                    try:
                        pix = page.get_pixmap(dpi=dpi, clip=final_clip)
                        save_pixmap_clean(pix, out_path)
                    except Exception as render_err:
                        # 渲染/落盘是 I/O 级硬失败：记录到 render_failures 供
                        # 主入口汇总为非零退出码，不能只当普通质量存疑。
                        if render_failures is not None:
                            render_failures.append({
                                "kind": "table",
                                "id": ident,
                                "page": pno + 1,
                                "error": str(render_err),
                            })
                        raise

                    # A0-1: 落盘最终渲染框（只记录，不改变任何截图行为）
                    final_bbox = [final_clip.x0, final_clip.y0, final_clip.x1, final_clip.y1]
                    caption_bbox_list = [
                        float(caption_bbox.x0),
                        float(caption_bbox.y0),
                        float(caption_bbox.x1),
                        float(caption_bbox.y1),
                    ]
                    assessment_reference = table_assessment_clip
                    # A height-limited crop cannot prove completeness by checking
                    # only inside that same window.
                    reaches_height_limit = (
                        direction == "below" and final_clip.y1 >= table_assessment_clip.y1 - 6
                        or direction == "above" and final_clip.y0 <= table_assessment_clip.y0 + 6
                    )
                    if reaches_height_limit:
                        assessment_reference = table_search_clip
                    table_band_open = table_remainder_is_open(
                        final_clip, assessment_reference, text_lines, direction
                    )

                    # 自评信号：最终框是否仍留着远侧正文段落 / 是否把表头切在框外。
                    # 两个探测只读不改几何，复用与精修同一套判据。
                    far_side_body = trim_table_clip_far_side_body(
                        final_clip, caption_bbox, text_lines, direction
                    ) != final_clip
                    header_clipped = expand_clip_to_nearby_table_header(
                        table_search_clip, final_clip, text_lines, caption_bbox, direction
                    ).y0 < final_clip.y0 - 0.5

                    records.append(apply_assessment(
                        AttachmentRecord(
                            kind='table',
                            ident=ident,
                            page=pno + 1,
                            caption=full_caption_text,
                            out_path=out_path,
                            continued=is_continued,
                            debug_artifacts=debug_artifacts,
                            final_bbox=final_bbox,
                            caption_bbox=caption_bbox_list,
                            content_bboxes=[list(final_bbox)],
                        ),
                        assess_extraction(
                            AssessmentInput(
                                kind="table",
                                ident=ident,
                                caption=full_caption_text,
                                caption_score=caption_score,
                                is_body_citation=is_likely_reference_context(full_caption_text),
                                text_pollution=polluted and not looks_like_table_text(final_clip, text_lines),
                                table_band_open=table_band_open,
                                object_truncation=objects_truncated_on_far_side(
                                    final_bbox,
                                    [table_search_clip.x0, table_search_clip.y0, table_search_clip.x1, table_search_clip.y1],
                                    [
                                        [rect.x0, rect.y0, rect.x1, rect.y1]
                                        for rect in (image_rects + vector_rects)
                                    ],
                                    direction,
                                    ink_probe=page_ink_probe,
                                ) or text_crosses_clip_boundary(
                                    final_bbox,
                                    [list(rect) for rect, _fs, text in text_lines if text.strip()],
                                    min_inside_height_ratio=0.5,
                                ),
                                header_clipped=header_clipped,
                                far_side_body=far_side_body,
                                weak_anchor=weak_anchor,
                            )
                        ),
                    ))

                    logger.info(f"Extracted Table {ident} from page {pno + 1}: {out_path}")
                except Exception as e:
                    # 渲染失败时回退计数，否则该编号会被后续页面当成已处理而永久跳过
                    seen_counts[ident] -= 1
                    if seen_counts[ident] == 0:
                        del seen_counts[ident]
                    logger.warning(f"Failed to extract Table {ident}: {e}")

    from .table_continuation import recover_table_continuations
    recover_table_continuations(doc, records, out_dir, dpi=dpi, debug_visual=debug_visual,
                                render_failures=render_failures)
    logger.info(f"Extracted {len(records)} tables from {pdf_name}")
    return records


# ============================================================================
# 向后兼容
# ============================================================================

# 提供与旧代码兼容的别名
_extract_tables = extract_tables
