#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Commit 09: Layout Model（版式模型）

从 extract_pdf_assets.py 抽离的版式驱动提取相关代码。

包含：
- classify_text_types: 文本类型分类
- detect_columns: 检测单栏/双栏布局
- build_text_blocks: 构建文本区块
- detect_vacant_regions: 检测留白区域
- adjust_clip_with_layout: 使用版式信息优化裁剪
- should_enable_layout_driven: 判断是否需要启用版式驱动
"""

from __future__ import annotations

import logging
import re
from bisect import bisect_right
from statistics import median
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from .pdf_backend import open_pdf

# 尝试导入 fitz
try:
    import fitz
except ImportError:
    fitz = None  # type: ignore

# 避免循环导入
if TYPE_CHECKING:
    from .models import DocumentLayoutModel, EnhancedTextUnit, TextBlock

# 模块日志器
logger = logging.getLogger(__name__)


# ============================================================================
# 文本类型分类
# ============================================================================

def classify_text_types(
    all_units: Dict[int, List["EnhancedTextUnit"]],
    typical_font_size: float,
    typical_font_name: str,
    page_width: float,
    debug: bool = False
) -> Dict[int, List["EnhancedTextUnit"]]:
    """
    基于规则的文本类型分类器。

    分类规则：
    1. Caption（图注/表注）: 匹配正则 + 字号略小于正文
    2. Title（标题）: 加粗 + 字号大
    3. List（列表）: bullet点或编号
    4. In-Figure Text（图表内文字）: 字体不同/字号小/短文本
    5. Paragraph（段落）: 默认类型

    Args:
        all_units: 按页组织的文本单元字典
        typical_font_size: 典型字号
        typical_font_name: 典型字体名
        page_width: 页面宽度
        debug: 调试模式

    Returns:
        分类后的文本单元字典
    """
    if debug:
        print("\n[DEBUG] Text Type Classification")
        print("=" * 70)
        print(f"Typical font size: {typical_font_size:.1f}pt")
        print(f"Typical font name: {typical_font_name}")
        print(f"Page width: {page_width:.1f}pt")

    # 与 idents.py / caption_detection.py 同一口径：支持 Extended Data /
    # Supplementary 前缀、Tab. 缩写与中文「图1」无空格写法；此前只认
    # 「Figure 1」这种带空格的写法，其余题注被判成正文。
    caption_pattern = re.compile(
        r'^\s*(?:(?:Extended\s+Data|Supplementary)\s+)?'
        r'(?P<label>Figure|Table|Fig\.?|Tab\.?|图表|附图|图|表)'
        r'(?:\s*[A-Z]?\d|\s*[0-9０-９])',
        re.I,
    )

    for pno, units in all_units.items():
        if debug and pno == 0:
            print(f"\n[Page {pno+1}] Classifying {len(units)} text units...")

        for unit in units:
            text_stripped = unit.text.strip()

            # 规则1: Caption检测
            caption_match = caption_pattern.match(text_stripped)
            if caption_match:
                # 只看行首的 label token；用子串判断会让含 "config"、
                # "significant" 的 Table 题注被错分成 figure
                label = caption_match.group('label').lower()
                if label.startswith('fig') or label in ('图', '附图', '图表'):
                    unit.text_type = 'caption_figure'
                else:
                    unit.text_type = 'caption_table'
                unit.confidence = 0.95
                if debug and pno == 0:
                    print(f"  Caption: {text_stripped[:50]}...")
                continue

            # 规则2: Title检测
            if unit.font_weight == 'bold':
                ratio = unit.font_size / typical_font_size
                if ratio > 1.3:
                    unit.text_type = 'title_h1'
                    unit.confidence = 0.90
                elif ratio > 1.15:
                    unit.text_type = 'title_h2'
                    unit.confidence = 0.85
                elif ratio > 1.05:
                    unit.text_type = 'title_h3'
                    unit.confidence = 0.80
                else:
                    text_len = len(text_stripped)
                    is_numbered_title = bool(re.match(r'^\d+(\.\d+)*\s+[A-Z]', text_stripped))

                    if is_numbered_title or (text_len < 60 and text_len > 5):
                        unit.text_type = 'title_h3'
                        unit.confidence = 0.75
                    else:
                        unit.text_type = 'paragraph'
                        unit.confidence = 0.70
                if debug and pno == 0 and unit.text_type.startswith('title'):
                    print(f"  {unit.text_type.upper()}: {text_stripped[:40]}...")
                continue

            # 规则3: List检测
            if re.match(r'^\s*[•\-\*]\s+', text_stripped) or re.match(r'^\s*\d+[\.\)]\s+', text_stripped):
                unit.text_type = 'list'
                unit.confidence = 0.85
                continue

            # 规则4: Equation检测
            special_chars = set('∫∑∏√±≈≠≤≥∞αβγδθλμσΔΩ')
            if len(set(text_stripped) & special_chars) > 0 and unit.bbox.width < 0.6 * page_width:
                unit.text_type = 'equation'
                unit.confidence = 0.75
                continue

            # 规则5: In-Figure Text检测
            is_different_font = (typical_font_name.lower() not in unit.font_name.lower() and
                                unit.font_name.lower() not in typical_font_name.lower())
            is_small_font = unit.font_size < 0.85 * typical_font_size
            is_short_text = len(text_stripped) < 30
            is_narrow = unit.bbox.width < 0.4 * page_width

            infig_score = 0
            if is_different_font:
                infig_score += 2
            if is_small_font:
                infig_score += 1
            if is_short_text and is_narrow:
                infig_score += 1

            if infig_score >= 2:
                unit.text_type = 'in_figure_text'
                unit.confidence = 0.70
                if debug and pno == 0:
                    print(f"  In-Figure Text: {text_stripped[:30]}... (font={unit.font_name}, size={unit.font_size:.1f})")
                continue

            # 默认: Paragraph
            unit.text_type = 'paragraph'
            unit.confidence = 0.60

    return all_units


# ============================================================================
# 栏位检测
# ============================================================================

def detect_columns(
    all_units: Dict[int, List["EnhancedTextUnit"]],
    page_width: float,
    debug: bool = False,
    *,
    dual_confirmed: Optional[bool] = None,
) -> Tuple[int, float, Dict[int, List["EnhancedTextUnit"]]]:
    """
    检测文档是单栏还是双栏。

    方法：统计段落文本的 x0 分布，检测双峰。

    Args:
        all_units: 按页组织的文本单元字典
        page_width: 页面宽度
        debug: 调试模式
        dual_confirmed: 文本层的文档级双栏判定（None 表示调用方没有这一结论）。
            直方图判出双栏时还须它确认：单栏文档里并排的表格、左右分列的标签
            同样会形成双峰，而文本层的判定带有满宽主导页、并排表格页、框线
            表格单元格等守卫。不确认时回落单栏，图框不会被夹到半页。

    Returns:
        (num_columns, column_gap, updated_units):
        - num_columns: 1=单栏, 2=双栏
        - column_gap: 双栏时的栏间距
        - updated_units: 标注了栏位的文本单元
    """
    if debug:
        print("\n[DEBUG] Column Detection")
        print("=" * 70)

    # 先按原口径采样最前面 5 页的段落文本；字号参照取同页通栏正文，避免后面单栏页的
    # 大字号把前面双栏正文的小字号窄行全部滤掉（CHK-094）。
    x0_values = []
    width_values = []
    narrow_samples = 0

    def _collect_page(pno: int, narrow_only: bool) -> None:
        nonlocal narrow_samples
        units = all_units.get(pno, [])
        page_wide_sizes = [
            float(unit.font_size)
            for unit in units
            if unit.text_type == 'paragraph' and unit.bbox.width >= page_width * 0.62
        ]
        body_size = (
            float(median(page_wide_sizes)) if len(page_wide_sizes) >= 2 else 0.0
        )
        for unit in units:
            if unit.text_type != 'paragraph':
                continue
            narrow = unit.bbox.width < page_width * 0.62
            if narrow_only and not narrow:
                continue
            if (
                body_size > 0 and narrow
                and float(unit.font_size) < body_size * 0.85
            ):
                continue
            if narrow:
                narrow_samples += 1
            x0_values.append(unit.bbox.x0)
            width_values.append(unit.bbox.width)

    first_pages = list(all_units.keys())[:5]
    for pno in first_pages:
        _collect_page(pno, narrow_only=False)

    # 提供栏位证据的页：窄段落至少 6 行。只看最前面 5 页会漏掉正文到后面才分栏的
    # 文档（CHK-101 / BUG-239）；前 5 页里的缩进引用、目录也可能凑够 6 行窄行，
    # 让采样停在并不是双栏的前几页。
    evidence_pages = [
        pno for pno, units in all_units.items()
        if sum(
            1 for unit in units
            if unit.text_type == 'paragraph' and unit.bbox.width < page_width * 0.62
        ) >= 6
    ]

    # CHK-106 / WP-2.1：文本层已经确认整篇双栏时，按全文档的证据页采样，不再局限
    # 前 5 页；只取窄行，避免通栏行把栏距估算带偏。文本层未确认时维持原口径。
    if dual_confirmed is True and evidence_pages:
        x0_values.clear()
        width_values.clear()
        narrow_samples = 0
        for pno in evidence_pages:
            _collect_page(pno, narrow_only=True)
    elif narrow_samples < 6 and len(all_units) > len(first_pages) and evidence_pages:
        x0_values.clear()
        width_values.clear()
        narrow_samples = 0
        for pno in evidence_pages[:10]:
            _collect_page(pno, narrow_only=True)

    if not x0_values or len(x0_values) < 10:
        if debug:
            print("Insufficient paragraph samples, assuming single column")
        num_columns = 1
        column_gap = 0.0
        for units in all_units.values():
            for unit in units:
                unit.column = -1
        return num_columns, column_gap, all_units

    # 使用标准库进行直方图分析，分桶规则与 numpy.histogram 一致。
    bin_count = 20
    first_edge = min(x0_values)
    last_edge = max(x0_values)
    if first_edge == last_edge:
        first_edge -= 0.5
        last_edge += 0.5
    bin_width = (last_edge - first_edge) / bin_count
    bins = [first_edge + i * bin_width for i in range(bin_count)] + [last_edge]
    hist = [0] * bin_count
    bin_values: List[List[float]] = [[] for _ in range(bin_count)]
    for value in x0_values:
        bin_idx = max(0, min(bin_count - 1, bisect_right(bins, value) - 1))
        hist[bin_idx] += 1
        bin_values[bin_idx].append(value)

    threshold = (sum(hist) / bin_count) * 1.5
    peaks_idx = [i for i, count in enumerate(hist) if count > threshold]

    if len(peaks_idx) >= 2:
        top_peaks = sorted(peaks_idx, key=lambda i: hist[i], reverse=True)[:2]
        top_peaks.sort()

        peak1_x = sum(bin_values[top_peaks[0]]) / len(bin_values[top_peaks[0]])
        peak2_x = sum(bin_values[top_peaks[1]]) / len(bin_values[top_peaks[1]])

        # 栏间距估计：两峰间距 = 左栏宽 + 栏间距，与文本层 _column_peaks 同源。
        # 左右峰簇各有 ≥3 条且两栏中位行宽均 ≥ 0.15 * page_width 时用左栏中位行宽，
        # 兼容左窄右宽不等宽双栏（ADJ-017/BUG-269）且防单栏短标签列误触发。
        cluster_tol = max(12.0, page_width * 0.04)
        left_widths = [
            w for x, w in zip(x0_values, width_values)
            if abs(x - peak1_x) <= cluster_tol and x + w <= peak2_x + cluster_tol
        ]
        right_widths = [
            w for x, w in zip(x0_values, width_values)
            if abs(x - peak2_x) <= cluster_tol
        ]
        if (
            peak1_x <= 0.25 * page_width
            and len(left_widths) >= 3
            and len(right_widths) >= 3
            and float(median(left_widths)) >= 0.24 * page_width
            and float(median(right_widths)) >= 0.24 * page_width
        ):
            ref_left_width = float(median(left_widths))
        else:
            ref_left_width = float(median(width_values))
        candidate_gap = peak2_x - peak1_x - ref_left_width
        peak_sep = peak2_x - peak1_x
        valid_gap = 0 < candidate_gap <= 0.30 * page_width
        valid_sep = 0.18 * page_width <= peak_sep <= 0.70 * page_width

        if not (valid_gap and valid_sep):
            num_columns = 1
            column_gap = 0.0

            if debug:
                print("Rejected TWO-column candidate:")
                print(f"  Left peak x0 ≈ {peak1_x:.1f}pt")
                print(f"  Right peak x0 ≈ {peak2_x:.1f}pt")
                print(f"  Candidate gap ≈ {candidate_gap:.1f}pt")
                print(f"  Peak separation ≈ {peak_sep:.1f}pt")

            for units in all_units.values():
                for unit in units:
                    unit.column = -1
        else:
            num_columns = 2
            column_gap = candidate_gap
            mid_x = (peak1_x + peak2_x) / 2

            if debug:
                print(f"Detected TWO columns:")
                print(f"  Left column x0 ≈ {peak1_x:.1f}pt")
                print(f"  Right column x0 ≈ {peak2_x:.1f}pt")
                print(f"  Column gap ≈ {column_gap:.1f}pt")

            for units in all_units.values():
                for unit in units:
                    unit.column = 0 if unit.bbox.x0 < mid_x else 1
    else:
        num_columns = 1
        column_gap = 0.0

        if debug:
            print(f"Detected SINGLE column")

        for units in all_units.values():
            for unit in units:
                unit.column = -1

    if num_columns >= 2 and dual_confirmed is False:
        # 文本层不认这次双栏：双峰来自并排的表格或标签，不是双栏正文。
        num_columns = 1
        column_gap = 0.0
        for units in all_units.values():
            for unit in units:
                unit.column = -1

        if debug:
            print("Rejected TWO-column result: not confirmed by the text layer")

    return num_columns, column_gap, all_units


# ============================================================================
# 文本区块构建
# ============================================================================

def build_text_blocks(
    all_units: Dict[int, List["EnhancedTextUnit"]],
    typical_line_height: float,
    debug: bool = False
) -> Dict[int, List["TextBlock"]]:
    """
    将相邻的文本单元聚合成文本区块。

    聚合规则：
    1. 同类型（如都是 paragraph）
    2. 垂直距离 < 2×typical_line_height
    3. 同一栏

    Args:
        all_units: 按页组织的文本单元字典
        typical_line_height: 典型行高
        debug: 调试模式

    Returns:
        按页组织的文本区块字典
    """
    from .models import TextBlock

    if fitz is None:
        return {}

    if debug:
        print("\n[DEBUG] Building Text Blocks")
        print("=" * 70)
        print(f"Typical line height: {typical_line_height:.1f}pt")

    all_blocks: Dict[int, List[TextBlock]] = {}

    for pno, units in all_units.items():
        if not units:
            all_blocks[pno] = []
            continue

        # 双栏页左右栏的行 y0 交错：只按 y0 排序会让同栏相邻行被异栏行隔开，
        # same_column 每次都为 False，每组只剩 1 行，len>=2 的正文组全部丢弃。
        # 先按栏（单栏为 -1）再按 y0，保证同栏行连续。
        def _column_key(unit: Any) -> int:
            column = getattr(unit, "column", -1)
            return -1 if column is None or int(column) < 0 else int(column)

        sorted_units = sorted(
            units, key=lambda u: (_column_key(u), u.bbox.y0, u.bbox.x0)
        )

        blocks: List[TextBlock] = []
        current_block_units = [sorted_units[0]]
        current_type = sorted_units[0].text_type
        current_column = sorted_units[0].column

        for i in range(1, len(sorted_units)):
            unit = sorted_units[i]
            prev_unit = sorted_units[i-1]

            same_type = unit.text_type == current_type
            same_column = unit.column == current_column
            vertical_distance = unit.bbox.y0 - prev_unit.bbox.y1
            close_distance = vertical_distance < 2 * typical_line_height

            if same_type and same_column and close_distance:
                current_block_units.append(unit)
            else:
                # 创建新区块
                if current_type in ['paragraph', 'list'] and len(current_block_units) >= 2:
                    merged_bbox = fitz.Rect()
                    for u in current_block_units:
                        merged_bbox |= u.bbox
                    blocks.append(TextBlock(
                        bbox=merged_bbox,
                        units=current_block_units,
                        block_type=current_type + '_group',
                        page=pno,
                        column=current_column
                    ))
                elif current_type.startswith('title_') and len(current_block_units) >= 1:
                    merged_bbox = fitz.Rect()
                    for u in current_block_units:
                        merged_bbox |= u.bbox
                    blocks.append(TextBlock(
                        bbox=merged_bbox,
                        units=current_block_units,
                        block_type=current_type,
                        page=pno,
                        column=current_column
                    ))

                current_block_units = [unit]
                current_type = unit.text_type
                current_column = unit.column

        # 处理最后一个区块
        if current_type in ['paragraph', 'list'] and len(current_block_units) >= 2:
            merged_bbox = fitz.Rect()
            for u in current_block_units:
                merged_bbox |= u.bbox
            blocks.append(TextBlock(
                bbox=merged_bbox,
                units=current_block_units,
                block_type=current_type + '_group',
                page=pno,
                column=current_column
            ))
        elif current_type.startswith('title_') and len(current_block_units) >= 1:
            merged_bbox = fitz.Rect()
            for u in current_block_units:
                merged_bbox |= u.bbox
            blocks.append(TextBlock(
                bbox=merged_bbox,
                units=current_block_units,
                block_type=current_type,
                page=pno,
                column=current_column
            ))

        all_blocks[pno] = blocks

        if debug and pno == 0:
            print(f"[Page {pno+1}] Created {len(blocks)} text blocks")
            for i, block in enumerate(blocks[:5]):
                print(f"  Block {i+1}: {block.block_type}, {len(block.units)} units, bbox={block.bbox}")

    return all_blocks


# ============================================================================
# 留白区域检测
# ============================================================================

def detect_vacant_regions(
    all_blocks: Dict[int, List["TextBlock"]],
    doc: "fitz.Document",
    debug: bool = False
) -> Dict[int, List[Any]]:
    """
    识别页面中的留白区域（可能包含图表）。

    方法：
    1. 将页面划分为网格（50×50pt）
    2. 标记被文本区块覆盖的格子
    3. 连通未覆盖的格子，形成留白区域
    4. 过滤小区域

    Args:
        all_blocks: 按页组织的文本区块字典
        doc: PyMuPDF 文档对象
        debug: 调试模式

    Returns:
        按页组织的留白区域字典
    """
    if fitz is None:
        return {}

    if debug:
        print("\n[DEBUG] Detecting Vacant Regions")
        print("=" * 70)

    grid_size = 50
    try:
        import numpy as np
        from scipy.ndimage import label as scipy_label
    except ImportError:
        logger.warning("NumPy/SciPy not available; skipping vacant region detection for this document")
        if debug:
            print("[Page 1] NumPy/SciPy not available, skipping vacant region detection")
        return {pno: [] for pno in range(len(doc))}

    all_vacant: Dict[int, List[Any]] = {}

    for pno in range(len(doc)):
        page = doc[pno]
        page_rect = page.rect

        nx = int(page_rect.width / grid_size) + 1
        ny = int(page_rect.height / grid_size) + 1

        grid = np.zeros((ny, nx), dtype=bool)

        blocks = all_blocks.get(pno, [])
        for block in blocks:
            if block.block_type in ['paragraph_group', 'list_group']:
                x0_idx = max(0, int(block.bbox.x0 / grid_size))
                y0_idx = max(0, int(block.bbox.y0 / grid_size))
                x1_idx = min(nx, int(block.bbox.x1 / grid_size) + 1)
                y1_idx = min(ny, int(block.bbox.y1 / grid_size) + 1)
                grid[y0_idx:y1_idx, x0_idx:x1_idx] = True

        labeled_grid, num_features = scipy_label(~grid)

        vacant_rects = []
        for region_id in range(1, num_features + 1):
            coords = np.argwhere(labeled_grid == region_id)
            if len(coords) == 0:
                continue

            y_indices, x_indices = coords[:, 0], coords[:, 1]
            y0_idx = y_indices.min()
            y1_idx = y_indices.max()
            x0_idx = x_indices.min()
            x1_idx = x_indices.max()

            rect = fitz.Rect(
                x0_idx * grid_size,
                y0_idx * grid_size,
                min((x1_idx + 1) * grid_size, page_rect.width),
                min((y1_idx + 1) * grid_size, page_rect.height)
            )

            area_ratio = (rect.width * rect.height) / (page_rect.width * page_rect.height)
            if area_ratio > 0.05:
                vacant_rects.append(rect)

        all_vacant[pno] = vacant_rects

        if debug and pno == 0:
            print(f"[Page {pno+1}] Found {len(vacant_rects)} vacant regions")
            for i, rect in enumerate(vacant_rects[:3]):
                area_ratio = (rect.width * rect.height) / (page_rect.width * page_rect.height)
                print(f"  Region {i+1}: {rect}, area={area_ratio:.1%}")

    return all_vacant


# ============================================================================
# 版式优化裁剪
# ============================================================================

def adjust_clip_with_layout(
    clip_rect: Any,
    caption_rect: Any,
    layout_model: "DocumentLayoutModel",
    page_num: int,
    direction: str,
    debug: bool = False
) -> Any:
    """
    使用版式信息优化图表裁剪边界。

    策略：
    1. 检测 clip_rect 与正文段落的重叠
    2. 如果重叠过多，调整边界以贴合文本区块边界
    3. 使用文本区块边界作为"软约束"

    Args:
        clip_rect: 候选窗口
        caption_rect: 图注边界框
        layout_model: 版式模型
        page_num: 页码（0-based）
        direction: 图注方向（'above' | 'below'）
        debug: 调试模式

    Returns:
        调整后的边界框
    """
    if fitz is None:
        return clip_rect

    text_blocks = layout_model.text_blocks.get(page_num, [])
    if not text_blocks:
        return clip_rect

    protected_blocks = [b for b in text_blocks if b.block_type in ['paragraph_group', 'list_group'] or b.block_type.startswith('title_')]
    if not protected_blocks:
        return clip_rect

    # 区分内容区块和外部区块
    content_blocks = []
    external_blocks = []

    for block in protected_blocks:
        inter = clip_rect & block.bbox
        if inter.is_empty:
            external_blocks.append(block)
            continue

        overlap_with_clip = (inter.width * inter.height) / (block.bbox.width * block.bbox.height)

        # 处理标题
        if block.block_type.startswith('title_'):
            block_text = block.units[0].text.strip() if block.units else ""

            is_section_title = False
            if block_text:
                m = re.match(r'^(\d+(?:\.\d+)*)\s+(.*)$', block_text)
                if m:
                    after = (m.group(2) or "").strip()
                    if after and after[0].isalpha():
                        is_section_title = True

            if direction == 'below':
                dist_from_caption = block.bbox.y0 - caption_rect.y1
                dist_from_clip_far_edge = clip_rect.y1 - block.bbox.y0
            else:
                dist_from_caption = caption_rect.y0 - block.bbox.y1
                dist_from_clip_far_edge = block.bbox.y1 - clip_rect.y0

            is_near_far_edge = dist_from_clip_far_edge < 50

            should_exclude = False
            if is_section_title and dist_from_caption > 50:
                should_exclude = True
            elif is_near_far_edge and dist_from_caption > 100:
                should_exclude = True

            if should_exclude:
                external_blocks.append(block)
                continue

        if direction == 'below':
            if block.bbox.y0 >= caption_rect.y1 - 5 and overlap_with_clip > 0.5:
                content_blocks.append(block)
            else:
                external_blocks.append(block)
        else:
            if block.bbox.y1 <= caption_rect.y0 + 5 and overlap_with_clip > 0.5:
                content_blocks.append(block)
            else:
                external_blocks.append(block)

    # 计算外部区块重叠
    total_overlap_area = 0.0
    clip_area = clip_rect.width * clip_rect.height

    overlapping_blocks = []
    for block in external_blocks:
        inter = clip_rect & block.bbox
        if not inter.is_empty:
            overlap_area = inter.width * inter.height
            total_overlap_area += overlap_area
            overlap_ratio = overlap_area / clip_area
            threshold = 0.01 if block.block_type.startswith('title_') else 0.05
            if overlap_ratio > threshold:
                overlapping_blocks.append((block, inter, overlap_ratio))

    overlap_ratio_total = total_overlap_area / clip_area if clip_area > 0 else 0

    adjusted_clip = fitz.Rect(clip_rect)

    # 内容区块保护
    content_adjusted = False
    for block in content_blocks:
        if direction == 'below':
            if block.bbox.y0 < adjusted_clip.y0 < block.bbox.y1:
                adjusted_clip.y0 = block.bbox.y0 - 2
                content_adjusted = True
        else:
            if block.bbox.y0 < adjusted_clip.y1 < block.bbox.y1:
                adjusted_clip.y1 = block.bbox.y1 + 2
                content_adjusted = True

    if content_adjusted:
        return adjusted_clip

    # 边缘敏感裁剪
    try:
        typical_lh = getattr(layout_model, "typical_line_height", None)
        edge_strip_h = max(30.0, (3.0 * typical_lh) if (typical_lh and typical_lh > 0) else 45.0)
    except Exception:
        edge_strip_h = 45.0

    if direction == 'above':
        far_strip = fitz.Rect(adjusted_clip.x0, adjusted_clip.y0, adjusted_clip.x1, min(adjusted_clip.y1, adjusted_clip.y0 + edge_strip_h))
        candidate_blocks = []
        for b in protected_blocks:
            inter = b.bbox & far_strip
            if inter.is_empty:
                continue
            w_ratio = inter.width / max(1.0, adjusted_clip.width)
            if b.block_type.startswith('title_') or w_ratio >= 0.35:
                candidate_blocks.append((b, w_ratio))
        if candidate_blocks:
            new_y0 = max(b.bbox.y1 for (b, _) in candidate_blocks) + 6.0
            if new_y0 > adjusted_clip.y0 + 1e-3:
                adjusted_clip.y0 = min(new_y0, adjusted_clip.y1 - 10.0)
    else:
        far_strip = fitz.Rect(adjusted_clip.x0, max(adjusted_clip.y0, adjusted_clip.y1 - edge_strip_h), adjusted_clip.x1, adjusted_clip.y1)
        candidate_blocks = []
        for b in protected_blocks:
            inter = b.bbox & far_strip
            if inter.is_empty:
                continue
            w_ratio = inter.width / max(1.0, adjusted_clip.width)
            if b.block_type.startswith('title_') or w_ratio >= 0.35:
                candidate_blocks.append((b, w_ratio))
        if candidate_blocks:
            new_y1 = min(b.bbox.y0 for (b, _) in candidate_blocks) - 6.0
            if new_y1 < adjusted_clip.y1 - 1e-3:
                adjusted_clip.y1 = max(new_y1, adjusted_clip.y0 + 10.0)

    edge_changed = (abs(adjusted_clip.y0 - clip_rect.y0) > 1e-3) or (abs(adjusted_clip.y1 - clip_rect.y1) > 1e-3)

    has_title_overlap = any(b.block_type.startswith('title_') for b, _, _ in overlapping_blocks)

    if overlap_ratio_total < 0.20 and not has_title_overlap and not edge_changed:
        return clip_rect

    # 验证调整后的窗口
    if adjusted_clip.height < 0.5 * clip_rect.height or adjusted_clip.height < 40:
        return clip_rect

    return adjusted_clip


# ============================================================================
# 版式驱动检测
# ============================================================================

def should_enable_layout_driven(pdf_path: str, debug: bool = False) -> Tuple[bool, str]:
    """
    快速预扫描 PDF，判断是否需要启用版式驱动提取。

    检测标准（满足任一即启用）：
    1. 双栏布局
    2. 图表附近存在密集正文段落
    3. 页面文本区块复杂度高

    Args:
        pdf_path: PDF 文件路径
        debug: 调试模式

    Returns:
        (enable, reason): 是否启用，以及原因说明
    """
    if fitz is None:
        return False, "PyMuPDF not available"

    try:
        doc = open_pdf(pdf_path)
    except Exception as e:
        return False, f"cannot open PDF: {e}"

    try:
        figure_table_pages = set()
        total_pages = len(doc)

        fig_table_pattern = re.compile(r'(Figure|Fig\.?|Table|Tab\.?)\s*\d', re.IGNORECASE)
        for pno in range(total_pages):
            page = doc[pno]
            text = page.get_text("text")[:2000]
            if fig_table_pattern.search(text):
                figure_table_pages.add(pno)

        sample_pages = set()
        sample_pages.add(0)
        sample_pages.add(total_pages // 2)
        sample_pages.add(total_pages - 1)
        for pno in sorted(figure_table_pages)[:3]:
            sample_pages.add(pno)
        sample_pages = {p for p in sample_pages if 0 <= p < total_pages}

        sample_count = len(sample_pages)
        sample_pages_list = sorted(sample_pages)

        dual_column_pages = 0
        dense_text_pages = 0
        figure_with_dense_text = 0

        for pno in sample_pages_list:
            page = doc[pno]
            page_rect = page.rect
            page_width = page_rect.width

            blocks = page.get_text("dict")["blocks"]
            text_blocks = [b for b in blocks if b.get("type") == 0]

            if not text_blocks:
                continue

            x_centers = []
            for block in text_blocks:
                bbox = block.get("bbox", (0, 0, 0, 0))
                x_center = (bbox[0] + bbox[2]) / 2
                x_centers.append(x_center)

            if x_centers:
                left_count = sum(1 for x in x_centers if x < page_width * 0.4)
                right_count = sum(1 for x in x_centers if x > page_width * 0.6)
                if left_count >= 3 and right_count >= 3:
                    dual_column_pages += 1

            total_text_area = sum(
                (b["bbox"][2] - b["bbox"][0]) * (b["bbox"][3] - b["bbox"][1])
                for b in text_blocks
            )
            page_area = page_rect.width * page_rect.height
            text_density = total_text_area / page_area if page_area > 0 else 0

            if text_density > 0.4:
                dense_text_pages += 1

            images = page.get_images(full=True)
            if images and text_density > 0.3:
                figure_with_dense_text += 1

        if dual_column_pages >= sample_count * 0.5:
            return True, f"dual-column layout detected ({dual_column_pages}/{sample_count} pages)"

        if figure_with_dense_text >= 2:
            return True, f"dense text near figures ({figure_with_dense_text} pages)"

        if dense_text_pages >= sample_count * 0.6:
            return True, f"high text density ({dense_text_pages}/{sample_count} pages)"

        return False, "simple layout, layout-driven not needed"

    except Exception as e:
        return False, f"detection error: {e}"
    finally:
        try:
            doc.close()
        except Exception as close_e:
            logger.warning(f"Failed to close PDF after layout detection: {close_e}")


# ============================================================================
# 向后兼容别名
# ============================================================================

_classify_text_types = classify_text_types
_detect_columns = detect_columns
_build_text_blocks = build_text_blocks
_detect_vacant_regions = detect_vacant_regions
_adjust_clip_with_layout = adjust_clip_with_layout
_should_enable_layout_driven = should_enable_layout_driven
