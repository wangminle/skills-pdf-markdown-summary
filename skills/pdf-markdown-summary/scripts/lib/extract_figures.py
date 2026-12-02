#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Commit 12+: Figure 提取主循环

从 extract_pdf_assets.py 抽离的 Figure 提取逻辑。

V0.4.0 更新：集成完整的 Phase A/B/C/D 文本裁切与验收逻辑

这个模块提供 extract_figures() 函数，用于从 PDF 中提取 Figure 图像。

主要处理流程：
1. 预扫描建立 Caption 索引（智能 Caption 检测）
2. 自适应参数计算（基于文档行高）
3. 全局锚点方向判定
4. 逐页扫描 Figure Caption
5. 裁剪窗口计算与精裁（Phase A/B/C/D）
6. 验收检查与回退机制
7. 渲染与保存
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional, Set, Tuple

from .pdf_backend import PDFDocument, create_rect, managed_pdf_document

# 导入本地模块
from .models import AttachmentRecord, CaptionBlock, CaptionIndex, DocumentLayoutModel
from .idents import FIGURE_LINE_RE, build_output_basename, extract_figure_ident, line_text_skip_superscript, stable_debug_number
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
    text_crosses_clip_boundary,
    select_index_candidate,
)
from .acceptance import (
    adaptive_acceptance_thresholds,
    compute_clip_quality_metrics,
    detect_text_pollution,
    estimate_far_side_text_coverage,
    evaluate_refinement_acceptance,
)
from .clip_limit import (
    limit_clip_by_neighbor_captions,
    limit_clip_by_text_blocks,
    limit_clip_for_wrapped_side_text,
    refine_clip_x_range,
    snap_clip_edges,
    snap_clip_to_contained_text_lines,
)
from .far_side import detect_far_side_text_evidence, trim_far_side_text_post_autocrop
from .figure_post import (
    expand_clip_to_nearby_figure_objects,
    expand_clip_to_nearby_figure_title,
    pad_figure_clip_near_caption,
    recover_clip_label_columns_without_objects,
    trim_far_side_noise_before_content,
    trim_figure_top_equation_number_fragment,
)
from .object_refine import merge_rects, refine_clip_by_objects
from .pixel_detect import (
    autocrop_x_range_with_object_support,
    build_text_masks_px,
    detect_content_bbox_pixels,
    make_ink_probe,
)
from .text_trim import _trim_lingering_body_before_objects, trim_clip_head_by_text_v2
from .extract_helpers import (
    collect_image_rects,
    collect_draw_items,
    collect_text_lines,
    estimate_document_line_metrics,
    DrawItem,
)
from .direction import (
    compute_global_anchor,
    correct_bare_figure_caption_direction,
    determine_direction,
    score_local_direction,
)
from .layout_model import adjust_clip_with_layout
from .debug_visual import create_debug_stage, save_debug_visualization
from .extraction_logger import log_event
from .models import DebugStageInfo
from .output import get_unique_path

# 模块日志器
logger = logging.getLogger(__name__)

def _fallback_wider_than_figure_objects(
    candidate: Any,
    object_rects: List[Any],
    *,
    margin_x: float,
) -> bool:
    """回退框是否比图的可见对象宽出太多（通常是把旁边一栏的正文/表格圈进来）。

    ADJ-021：左栏图精修被拒后，phase_b/baseline 可能仍是整页宽框；框越宽，
    ``detect_text_pollution`` 的相对行宽判据越不容易触发（整页框里栏宽只占
    一半），于是错误框会以 accepted 落盘。这里用图自身对象（图像/矢量）的
    外接宽度做绝对口径：超过对象宽度 1.6 倍（且超出两侧边距）即视为污染。
    """
    selected = [rect for rect in object_rects if (rect & candidate).get_area() > 0]
    if not selected:
        return False
    object_width = max(rect.x1 for rect in selected) - min(rect.x0 for rect in selected)
    if object_width <= 1.0:
        return False
    limit = max(object_width * 1.6, object_width + 2.0 * max(0.0, margin_x))
    return candidate.width > limit


@managed_pdf_document
def extract_figures(
    pdf_path: str,
    out_dir: str,
    dpi: int = 300,
    clip_height: float = 650.0,
    margin_x: float = 20.0,
    caption_gap: float = 3.0,
    max_caption_chars: int = 160,
    max_caption_words: int = 12,
    min_figure: int = 1,
    max_figure: int = 999,
    autocrop: bool = False,
    autocrop_pad_px: int = 30,
    autocrop_white_threshold: int = 250,
    below_figs: Optional[List[str]] = None,
    above_figs: Optional[List[str]] = None,
    # A: text-trim options
    text_trim: bool = False,
    text_trim_width_ratio: float = 0.5,
    text_trim_font_min: float = 7.0,
    text_trim_font_max: float = 16.0,
    text_trim_gap: float = 6.0,
    adjacent_th: float = 24.0,
    # A+: far-text trim options
    far_text_th: float = 300.0,
    far_text_para_min_ratio: float = 0.30,
    far_text_trim_mode: str = "aggressive",
    far_side_min_dist: float = 50.0,
    far_side_para_min_ratio: float = 0.12,
    # B: object connectivity options
    object_pad: float = 8.0,
    object_min_area_ratio: float = 0.010,
    object_merge_gap: float = 6.0,
    # D: text-mask assisted autocrop
    autocrop_mask_text: bool = False,
    mask_font_max: float = 14.0,
    mask_width_ratio: float = 0.5,
    mask_top_frac: float = 0.6,
    # Safety & integration
    refine_near_edge_only: bool = True,
    no_refine_figs: Optional[List[str]] = None,
    refine_safe: bool = True,
    autocrop_shrink_limit: float = 0.35,
    autocrop_min_height_px: int = 80,
    # Continuation handling
    allow_continued: bool = False,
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
    global_anchor: Optional[str] = None,
    global_anchor_margin: float = 0.02,
    # 渲染硬失败收集（I/O 级错误，区别于质量存疑）；传入列表时逐个追加，
    # 由调用方（extract_pdf_assets.main_modular）汇总为非零退出码。
    render_failures: Optional[List[Dict[str, Any]]] = None,
    _doc: Optional[PDFDocument] = None,
) -> List[AttachmentRecord]:
    """
    从 PDF 中提取 Figure 图像。

    这是一个复杂的函数，包含多个阶段的处理：
    1. 预扫描建立 Caption 索引（智能 Caption 检测）
    2. 自适应参数计算（基于文档行高）
    3. 全局锚点方向判定
    4. 逐页扫描 Figure Caption
    5. 裁剪窗口计算与精裁（Phase A/B/C/D）
    6. 验收检查与回退机制
    7. 渲染与保存

    Args:
        pdf_path: PDF 文件路径
        out_dir: 输出目录
        dpi: 渲染分辨率
        clip_height: 裁剪窗口高度（pt）
        margin_x: 水平边距（pt）
        caption_gap: Caption 与图像之间的间隙（pt）
        below_figs: 强制从 caption 下方取图的 Figure 列表
        above_figs: 强制从 caption 上方取图的 Figure 列表
        text_trim: 是否启用文本裁切
        autocrop: 是否启用白边自动裁切（Phase D）
        ... (更多参数见函数签名)

    Returns:
        AttachmentRecord 列表，记录提取的每个 Figure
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
    below_set: Set[str] = set([str(x).strip() for x in (below_figs or []) if str(x).strip()])
    above_set: Set[str] = set([str(x).strip() for x in (above_figs or []) if str(x).strip()])
    no_refine_set: Set[str] = set([str(x).strip() for x in (no_refine_figs or []) if str(x).strip()])

    # Smart Caption Detection: 预扫描建立索引
    caption_index: Optional[CaptionIndex] = None
    if smart_caption_detection:
        if debug_captions:
            print(f"\n{'='*60}")
            print(f"SMART CAPTION DETECTION ENABLED")
            print(f"{'='*60}")
        caption_index = build_caption_index(doc, figure_pattern=FIGURE_LINE_RE, table_pattern=None, debug=debug_captions, word_forms=caption_word_forms)
        if debug_captions and caption_index:
            print(f"[CAPTION_INDEX] Built with {len(caption_index.candidates)} keys for figures")

    # Adaptive Line Height: 统计文档行高
    typical_line_h: Optional[float] = None
    if adaptive_line_height:
        line_metrics = estimate_document_line_metrics(doc, sample_pages=5, debug=debug_captions)
        typical_line_h = line_metrics['typical_line_height']

        # 自适应参数计算
        if adjacent_th == 24.0:
            adjacent_th = 2.0 * typical_line_h
        if far_text_th == 300.0:
            far_text_th = 15.0 * typical_line_h
        if text_trim_gap == 6.0:
            text_trim_gap = 0.5 * typical_line_h
        if far_side_min_dist == 50.0:
            far_side_min_dist = 3.0 * typical_line_h

    # Global Anchor: 预扫描计算全局方向
    effective_global_anchor: Optional[str] = global_anchor
    if global_anchor == 'auto' or global_anchor is None:
        effective_global_anchor = compute_global_anchor(
            doc, FIGURE_LINE_RE,
            clip_height=clip_height,
            margin_x=margin_x,
            caption_gap=caption_gap,
            margin=global_anchor_margin,
            is_table=False,
            debug=debug_captions,
        )
        if debug_captions and effective_global_anchor:
            print(f"[GLOBAL_ANCHOR] Computed: {effective_global_anchor}")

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
            if item.orient == 'O':  # 其他形状
                vector_rects.append(item.rect)

        # 从 dict_data 收集图像
        image_rects = collect_image_rects(dict_data, page_rect)

        # 查找 Figure captions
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

                match = FIGURE_LINE_RE.match(text_stripped)
                if not match or caption_is_in_embedded_source(ln, source_caption_panels):
                    continue
                if is_caption_reference(text_stripped, blk, FIGURE_LINE_RE):
                    continue

                # 提取 Figure 编号
                ident = extract_figure_ident(match)
                if not ident:
                    continue

                # 检查编号范围
                try:
                    num = int(ident)
                    if num < min_figure or num > max_figure:
                        continue
                except ValueError:
                    pass  # 非数字编号（如 S1）

                # ============================================================
                # 修复1: 使用 CaptionIndex 过滤正文引用
                # ============================================================
                weak_anchor = False
                caption_score = 100.0
                if caption_index is not None:
                    best_on_page, weak_anchor = select_index_candidate(
                        caption_index, 'figure', ident, pno
                    )
                    if best_on_page is None:
                        if debug_captions:
                            logger.debug(f"Figure {ident} p{pno+1}: skipping non-anchor caption candidate")
                        continue
                    caption_score = float(best_on_page.score)

                    line_y0 = ln.get("bbox", [0, 0, 0, 0])[1]
                    line_bbox_x0 = ln.get("bbox", [0, 0, 0, 0])[0]
                    y_dist = abs(line_y0 - best_on_page.rect.y0)
                    x_dist = abs(line_bbox_x0 - best_on_page.rect.x0)
                    if y_dist > 30 or x_dist > 50:
                        if debug_captions:
                            logger.debug(f"Figure {ident} p{pno+1}: skipping non-best caption candidate (dist={y_dist:.0f}pt)")
                        continue

                # 检查是否已处理
                if ident in seen_counts and not allow_continued:
                    continue

                # ============================================================
                # 修复2: 多行 caption 合并 bbox 和文本
                # ============================================================
                caption_block = merge_caption_lines(
                    blk, ln_idx, FIGURE_LINE_RE,
                    typical_line_h=typical_line_h,
                    following_blocks=page_blocks[blk_idx + 1:],
                    word_forms=caption_word_forms,
                )
                if caption_block is None:
                    if debug_captions:
                        logger.debug(f"Figure {ident} p{pno+1}: skipping body-citation caption merge")
                    continue
                seen_counts[ident] = seen_counts.get(ident, 0) + 1
                is_continued = seen_counts[ident] > 1
                caption_bbox = caption_block.rect
                full_caption_text = caption_block.text

                # 构建文件名
                caption_for_name = full_caption_text[:max_caption_chars]
                basename = build_output_basename(
                    "figure",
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
                local_evidence = score_local_direction(
                    caption_bbox, page_rect,
                    image_rects, vector_rects,
                    clip_height=clip_height,
                    margin_x=margin_x,
                    caption_gap=caption_gap,
                    is_table=False,
                )

                direction = determine_direction(
                    caption_bbox,
                    page_rect,
                    ident,
                    global_anchor=effective_global_anchor,
                    forced_below=below_set,
                    forced_above=above_set,
                    is_table=False,
                    page_position_heuristic=True,
                    local_evidence=local_evidence,
                )
                figure_neighbor_caption_rects = []
                neighbor_caption_rects = []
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
                            if key.startswith("figure_"):
                                figure_neighbor_caption_rects.append(cand.rect)
                # 用户显式 --below/--above 优先级最高，禁止裸题注自动纠正覆盖。
                user_forced_direction = ident in (below_set or set()) or ident in (above_set or set())
                if not user_forced_direction:
                    direction = correct_bare_figure_caption_direction(
                        direction,
                        caption_bbox,
                        full_caption_text,
                        page_rect,
                        image_rects,
                        vector_rects,
                        figure_neighbor_caption_rects,
                        clip_height=clip_height,
                        caption_gap=caption_gap,
                    )

                # ================================================================
                # 计算基础裁剪窗口 (Baseline)
                # ================================================================
                x_left = page_rect.x0 + margin_x
                x_right = page_rect.x1 - margin_x

                if direction == 'above':
                    y_bottom = caption_bbox.y0 - caption_gap
                    y_top = max(page_rect.y0, y_bottom - clip_height)
                else:
                    y_top = caption_bbox.y1 + caption_gap
                    y_bottom = min(page_rect.y1, y_top + clip_height)

                base_clip = create_rect(x_left, y_top, x_right, y_bottom)
                base_clip = limit_clip_for_wrapped_side_text(
                    base_clip,
                    caption_bbox,
                    direction,
                    page_rect,
                    text_lines,
                    object_rects=image_rects + vector_rects,
                    layout_model=layout_model,
                    page_num=pno,
                )
                if caption_index is not None:
                    base_clip = limit_clip_by_neighbor_captions(
                        base_clip,
                        caption_bbox,
                        direction,
                        neighbor_caption_rects,
                        gap=caption_gap,
                    )

                if layout_model is not None:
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
                        gap=caption_gap,
                    )
                    base_clip = expand_clip_to_nearby_figure_title(
                        clip_before_text_block_limit,
                        base_clip,
                        text_lines,
                        direction,
                        page_rect=page_rect,
                    )
                    base_clip = expand_clip_to_nearby_figure_objects(
                        base_clip,
                        caption_bbox,
                        direction,
                        image_rects,
                        vector_rects,
                        page_rect,
                        neighbor_caption_rects,
                        gap=caption_gap,
                    )
                clip = create_rect(base_clip.x0, base_clip.y0, base_clip.x1, base_clip.y1)

                # ============================================================
                # Phase A: 文本裁切
                # ============================================================
                if text_trim and ident not in no_refine_set:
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
                        skip_adjacent_sweep=False,
                        object_rects=image_rects + vector_rects,
                        debug=debug_captions,
                    )

                clip_after_A = create_rect(clip.x0, clip.y0, clip.x1, clip.y1)

                # ================================================================
                # Phase B: 对象对齐
                # ================================================================
                if ident not in no_refine_set:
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
                        use_horizontal_union=False,
                        text_lines=text_lines,
                    )

                # ============================================================
                # 修复4: X 方向列感知裁剪
                # ============================================================
                if ident not in no_refine_set:
                    clip = refine_clip_x_range(
                        clip,
                        caption_bbox,
                        direction,
                        image_rects,
                        vector_rects,
                        page_rect,
                        layout_model=layout_model,
                        page_num=pno,
                        x_margin=margin_x,
                        min_width_ratio=0.30,
                        debug=debug_captions,
                        text_lines=text_lines,
                        ink_probe=page_ink_probe,
                    )

                clip_after_B = create_rect(clip.x0, clip.y0, clip.x1, clip.y1)

                # ================================================================
                # 版式驱动裁剪（如果提供了 layout_model）
                # ================================================================
                if layout_model is not None and ident not in no_refine_set:
                    clip = adjust_clip_with_layout(
                        clip,
                        caption_bbox,
                        layout_model,
                        pno,
                        direction,
                        debug=debug_captions,
                    )

                # ================================================================
                # Phase D: Autocrop（白边自动裁切）
                # ================================================================
                final_clip = clip

                if autocrop and ident not in no_refine_set:
                    try:
                        pix_for_analysis = page.get_pixmap(dpi=dpi, clip=clip)

                        mask_rects_px: Optional[List[Tuple[int, int, int, int]]] = None
                        if autocrop_mask_text:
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

                        if has_far_evidence:
                            if direction == 'above':
                                autocrop_clip = create_rect(
                                    autocrop_clip.x0,
                                    max(autocrop_clip.y0, far_limit),
                                    autocrop_clip.x1,
                                    autocrop_clip.y1
                                )
                            else:
                                autocrop_clip = create_rect(
                                    autocrop_clip.x0,
                                    autocrop_clip.y0,
                                    autocrop_clip.x1,
                                    min(autocrop_clip.y1, far_limit)
                                )

                        autocrop_clip, _ = trim_far_side_text_post_autocrop(
                            autocrop_clip, text_lines, direction,
                            typical_line_h=typical_line_h,
                            scan_lines=3,
                        )
                        autocrop_clip = trim_far_side_noise_before_content(
                            clip,
                            autocrop_clip,
                            direction,
                            image_rects,
                            vector_rects,
                            text_lines,
                            pad=max(8.0, object_pad),
                            # 墨迹否决只在对象模型失效的页面上生效（扫描页
                            # 的整页位图被当作页面载体过滤，矢量也全无）。
                            # 原生页的版面装饰横线是 0.4pt 描边路径，对象
                            # 集合里看不见，却会被像素探针当成「无文字的
                            # 图形边界」而否决掉页眉裁切，把页眉分隔线框进
                            # 截图。原生页的对象证据本就可靠，交给它决定。
                            ink_probe=(
                                page_ink_probe
                                if not (image_rects or vector_rects) else None
                            ),
                        )

                        autocrop_h = autocrop_clip.height
                        base_h = base_clip.height
                        min_h_px = autocrop_min_height_px / scale

                        if autocrop_h >= min_h_px and autocrop_h >= base_h * autocrop_shrink_limit:
                            final_clip = autocrop_clip
                        else:
                            # 高度守卫否决的是 y 收缩；x 收窄若有原生对象
                            # 支撑仍保留——栏位几何只能夹栏的内侧缘，外侧
                            # 页边距留白只有像素证据能去掉（BUG-138）。
                            x_only_clip = autocrop_x_range_with_object_support(
                                clip, autocrop_clip, image_rects + vector_rects,
                                text_lines=text_lines,
                            )
                            if x_only_clip is not None:
                                final_clip = x_only_clip
                            # 与 extract_tables 同一写法：日志如实陈述实际触发条件，
                            # 避免打印不成立的高度不等式误导排查（ISSUE-8）。
                            reason = "min-height" if autocrop_h < min_h_px else "shrink-limit"
                            logger.debug(
                                f"Figure {ident}: autocrop rejected "
                                f"(h={autocrop_h:.1f}, min_h_px={min_h_px:.1f}, "
                                f"shrink_limit_h={base_h * autocrop_shrink_limit:.1f}, reason={reason})"
                                + (", x range adopted" if x_only_clip is not None else "")
                            )
                    except Exception as e:
                        logger.warning(f"Figure {ident}: autocrop failed: {e}")

                clip_after_D = create_rect(final_clip.x0, final_clip.y0, final_clip.x1, final_clip.y1)

                if ident not in no_refine_set:
                    final_clip = expand_clip_to_nearby_figure_objects(
                        final_clip,
                        caption_bbox,
                        direction,
                        image_rects,
                        vector_rects,
                        page_rect,
                        neighbor_caption_rects,
                        gap=caption_gap,
                        max_expand=80.0,
                    )
                    final_clip = pad_figure_clip_near_caption(
                        final_clip,
                        caption_bbox,
                        direction,
                    )
                    final_clip = _trim_lingering_body_before_objects(
                        final_clip,
                        base_clip,
                        caption_bbox,
                        direction,
                        text_lines,
                        image_rects + vector_rects,
                        gap=text_trim_gap,
                    )
                    # 使用精裁前的搜索区恢复图内标题；phase A/B 已可能丢掉它。
                    # 放在正文裁切之后，防止小写图内标题再次被当成正文残片。
                    final_clip = expand_clip_to_nearby_figure_title(
                        base_clip, final_clip, text_lines, direction,
                        page_rect=page_rect,
                    )
                    # 对象全被过滤的扫描页：标签列只存在于 OCR 文本行里，
                    # 墨迹 autocrop 切掉的竖排/旁注标签按文本几何收回。
                    if not (image_rects or vector_rects):
                        final_clip = recover_clip_label_columns_without_objects(
                            final_clip, text_lines, caption_bbox, base_clip,
                        )
                    # 字形/OCR 行框比可见墨迹大 1-2pt：把大半在框内的行
                    # 完整收回，避免 text_crosses_clip_boundary 假性截断。
                    final_clip = snap_clip_to_contained_text_lines(
                        final_clip, text_lines, caption_bbox, direction,
                    )

                # ================================================================
                # 修复6: 增强验收检查
                # ================================================================
                polluted = False
                if refine_safe and ident not in no_refine_set:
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
                        is_table=False,
                        far_cov=far_cov,
                    )

                    base_metrics = compute_clip_quality_metrics(
                        page, base_clip, image_rects, vector_rects, dpi=72,
                    )
                    final_metrics = compute_clip_quality_metrics(
                        page, final_clip, image_rects, vector_rects, dpi=72,
                    )
                    # 门控与表路径（table_like_refined）同构：低比例保留只对
                    # 「框内以图形为主、无大面积正文」的候选开 后门；正文污染
                    # 框必须走验收回退。15f4e08 曾写死 True 架空全部比例判据。
                    polluted, pollution_reason = detect_text_pollution(final_clip, text_lines)
                    accepted, hard_reject, fallback_reason = evaluate_refinement_acceptance(
                        final_clip,
                        base_clip,
                        thresholds,
                        final_metrics=final_metrics,
                        base_metrics=base_metrics,
                        page_width=page_rect.width,
                        allow_low_ratio_keep=not polluted,
                    )

                    if polluted:
                        logger.info(f"Figure {ident}: polluted clip kept for review ({pollution_reason})")
                        log_event(
                            "refine_rejected",
                            pdf=pdf_name,
                            page=pno + 1,
                            kind="figure",
                            id=ident,
                            stage="final",
                            message=pollution_reason,
                            reason=pollution_reason,
                        )

                    if not accepted:
                        logger.info(
                            f"Figure {ident}: refined clip rejected ({fallback_reason}), falling back"
                        )
                        log_event(
                            "refine_fallback",
                            pdf=pdf_name,
                            page=pno + 1,
                            kind="figure",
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
                            # 与表格同一回退顺序：先取已收窄的 phase_d/phase_b，
                            # 最后才退到可能仍是全宽框的 phase_a。原顺序优先选中
                            # 未收窄的 phase_a，左栏图会回退成全宽框（ADJ-021）。
                            ("phase_d", clip_after_D),
                            ("phase_b", clip_after_B),
                            ("phase_a", clip_after_A),
                            ("baseline", base_clip),
                        ):
                            candidate_polluted, _ = detect_text_pollution(candidate, text_lines)
                            if candidate_polluted:
                                continue
                            if (
                                hard_reject
                                and stage_name != "baseline"
                                and candidate.width < page_rect.width * 0.15
                            ):
                                continue
                            if stage_name == "baseline" or candidate.height >= max(
                                80.0, base_clip.height * min(0.20, thresholds.height_ratio)
                            ):
                                fallback_clip = candidate
                                fallback_stage = stage_name
                                break

                        if fallback_clip is None:
                            fallback_clip = base_clip
                            fallback_stage = "baseline"

                        final_clip = fallback_clip
                        logger.debug(f"Figure {ident}: using {fallback_stage} clip")
                        log_event(
                            "refine_fallback_selected",
                            pdf=pdf_name,
                            page=pno + 1,
                            kind="figure",
                            id=ident,
                            stage=fallback_stage,
                            message=f"using {fallback_stage} clip after refinement rejection",
                        )

                        polluted, pollution_reason = detect_text_pollution(final_clip, text_lines)
                        # ADJ-021：整页宽的回退框在相对行宽判据下不显污染，但会把
                        # 图周围的正文一起圈入；按图对象宽度补一次绝对检查。
                        if not polluted and _fallback_wider_than_figure_objects(
                            final_clip, image_rects + vector_rects, margin_x=margin_x,
                        ):
                            polluted = True
                            pollution_reason = "fallback_wider_than_figure_objects"
                        if polluted:
                            logger.info(f"Figure {ident}: polluted fallback clip kept for review ({pollution_reason})")
                            log_event(
                                "refine_rejected",
                                pdf=pdf_name,
                                page=pno + 1,
                                kind="figure",
                                id=ident,
                                stage=fallback_stage,
                                message=pollution_reason,
                                reason=pollution_reason,
                            )

                if direction == "above" and refine_safe and ident not in no_refine_set:
                    final_clip = trim_figure_top_equation_number_fragment(
                        final_clip, text_lines, image_rects + vector_rects,
                    )

                # ================================================================
                # Debug 可视化（如果启用）
                # ================================================================
                debug_artifacts: List[str] = []
                if debug_visual:
                    try:
                        stages: List[DebugStageInfo] = [
                            create_debug_stage('baseline', base_clip),
                            create_debug_stage('phase_a', clip_after_A),
                            create_debug_stage('phase_b', clip_after_B),
                            create_debug_stage('phase_d', clip_after_D),
                            create_debug_stage('final', final_clip),
                        ]
                        debug_artifacts = save_debug_visualization(
                            page,
                            out_dir,
                            stable_debug_number(ident),
                            pno + 1,
                            stages=stages,
                            caption_rect=caption_bbox,
                            kind='figure',
                            layout_model=layout_model,
                        ) or []
                    except Exception as e:
                        logger.debug(f"Failed to save debug visualization for Figure {ident}: {e}")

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
                                "kind": "figure",
                                "id": ident,
                                "page": pno + 1,
                                "error": str(render_err),
                            })
                        raise

                    from .pixel_detect import estimate_ink_ratio

                    blank_render = estimate_ink_ratio(pix) < 1e-4

                    # A0-1: 落盘最终渲染框（只记录，不改变任何截图行为）
                    final_bbox = [final_clip.x0, final_clip.y0, final_clip.x1, final_clip.y1]
                    caption_bbox_list = [
                        float(caption_bbox.x0),
                        float(caption_bbox.y0),
                        float(caption_bbox.x1),
                        float(caption_bbox.y1),
                    ]
                    records.append(apply_assessment(
                        AttachmentRecord(
                            kind='figure',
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
                                kind="figure",
                                ident=ident,
                                caption=full_caption_text,
                                caption_score=caption_score,
                                is_body_citation=is_likely_reference_context(full_caption_text),
                                text_pollution=polluted,
                                object_truncation=objects_truncated_on_far_side(
                                    final_bbox,
                                    [base_clip.x0, base_clip.y0, base_clip.x1, base_clip.y1],
                                    [
                                        [rect.x0, rect.y0, rect.x1, rect.y1]
                                        for rect in (image_rects + vector_rects)
                                    ],
                                    direction,
                                    ink_probe=page_ink_probe,
                                ) or text_crosses_clip_boundary(
                                    final_bbox,
                                    [list(rect) for rect, _fs, text in text_lines if text.strip()],
                                    # 与表格路径（extract_tables.py / table_continuation.py）
                                    # 同一阈值：只擦到边缘 <50% 高度的邻行不算跨界，
                                    # 否则同页 figure 与 table 对同一几何给出相反结论。
                                    min_inside_height_ratio=0.5,
                                ),
                                weak_anchor=weak_anchor,
                                blank_render=blank_render,
                            )
                        ),
                    ))

                    logger.info(f"Extracted Figure {ident} from page {pno + 1}: {out_path}")
                except Exception as e:
                    # 渲染失败时回退计数，否则该编号会被后续页面当成已处理而永久跳过
                    seen_counts[ident] -= 1
                    if seen_counts[ident] == 0:
                        del seen_counts[ident]
                    logger.warning(f"Failed to extract Figure {ident}: {e}")

    logger.info(f"Extracted {len(records)} figures from {pdf_name}")
    return records


# ============================================================================
# 向后兼容
# ============================================================================

# 提供与旧代码兼容的别名
_extract_figures = extract_figures
