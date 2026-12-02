#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Commit 12: 提取辅助函数

包含 extract_figures 和 extract_tables 共享的辅助函数。

这些函数从 extract_pdf_assets.py 中抽离，用于支持图表提取主循环。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

# 尝试导入 fitz
try:
    import fitz
except ImportError:
    fitz = None  # type: ignore

from .models import DrawItem
from .pixel_detect import estimate_ink_ratio

# 模块日志器
logger = logging.getLogger(__name__)


def is_page_background_image(rect: Any, page_rect: Any) -> bool:
    """A nearly full-page bitmap is a page carrier, not a local figure."""
    overlap = rect & page_rect
    return (overlap.width >= page_rect.width * 0.90
            and overlap.height >= page_rect.height * 0.90)


def collect_image_rects(dict_data: Dict, page_rect: Any) -> List[Any]:
    has_text = any(
        span.get("text", "").strip()
        for block in dict_data.get("blocks", []) if block.get("type", 0) == 0
        for line in block.get("lines", []) for span in line.get("spans", [])
    )
    rects = [fitz.Rect(block["bbox"]) for block in dict_data.get("blocks", [])
             if block.get("type") == 1 and block.get("bbox")]
    return [rect for rect in rects
            if not (has_text and is_page_background_image(rect, page_rect))]


# ============================================================================
# 绘图项收集
# ============================================================================

def collect_draw_items(page: "fitz.Page") -> List[DrawItem]:
    """
    收集简化的绘图项（线条/矩形/路径）作为有方向的边界框。

    方向由边界框的长宽比确定：H（宽）、V（高）、O（其他）。

    Args:
        page: PyMuPDF 页面对象

    Returns:
        DrawItem 列表
    """
    if fitz is None:
        return []

    out: List[DrawItem] = []
    page_rect = getattr(page, "rect", None)
    page_area = (
        max(1.0, float(page_rect.width) * float(page_rect.height))
        if page_rect is not None
        else 0.0
    )
    prose_line_rects: Optional[List["fitz.Rect"]] = None

    def _get_prose_line_rects() -> Optional[List["fitz.Rect"]]:
        nonlocal prose_line_rects
        if prose_line_rects is not None:
            return prose_line_rects
        get_text = getattr(page, "get_text", None)
        if not callable(get_text) or page_rect is None:
            return None
        try:
            page_dict = get_text("dict")
        except Exception:
            return None
        min_w = float(page_rect.width) * 0.35
        rects: List["fitz.Rect"] = []
        for lr, _fs, txt in collect_text_lines(page_dict):
            if lr.width < min_w or lr.height <= 0:
                continue
            words = re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", txt or "")
            alpha_words = sum(1 for w in words if re.search(r"[A-Za-z\u4e00-\u9fff]", w))
            if (len(words) >= 5 and alpha_words >= 4) or len(re.findall(r"[\u4e00-\u9fff]", txt or "")) >= 8:
                rects.append(lr)
        prose_line_rects = rects
        return prose_line_rects

    try:
        for dr in page.get_drawings():
            r = dr.get("rect")
            if r is None:
                # 回退：drawing item 的第 0 项是命令名，几何对象位于后续字段。
                union: Optional[fitz.Rect] = None
                for it in dr.get("items", []):
                    for geometry in it[1:]:
                        if isinstance(geometry, fitz.Rect):
                            rb = fitz.Rect(geometry)
                        elif isinstance(geometry, fitz.Quad):
                            rb = geometry.rect
                        elif isinstance(geometry, fitz.Point):
                            rb = fitz.Rect(geometry.x, geometry.y, geometry.x, geometry.y)
                        else:
                            continue
                        union = rb if union is None else (union | rb)
                if union is None:
                    continue
                rect = fitz.Rect(*union)
            else:
                rect = fitz.Rect(*r)
            if rect.width <= 0 or rect.height <= 0:
                continue
            # 跳过覆盖整页或压在多行正文段落上的纯白无描边背景画布矩形（例如导出插图自带的
            # 整页白底画布），同时保留仅覆盖插图本身、未压在正文上的白色图表画布（如 LayoutLM p3）。
            if (
                page_rect is not None
                and dr.get("type") == "f"
                and dr.get("color") is None
            ):
                fill = dr.get("fill")
                if (
                    isinstance(fill, (tuple, list))
                    and len(fill) >= 1
                    and all(float(c) >= 0.99 for c in fill)
                ):
                    raw_area = float(rect.width) * float(rect.height)
                    inter = rect & page_rect
                    inter_area = (
                        float(inter.width) * float(inter.height)
                        if not inter.is_empty
                        else 0.0
                    )
                    overflows_page = (
                        rect.x0 < page_rect.x0 - 10.0
                        or rect.x1 > page_rect.x1 + 10.0
                        or rect.y0 < page_rect.y0 - 10.0
                        or rect.y1 > page_rect.y1 + 10.0
                    )
                    if inter_area >= 0.85 * page_area:
                        continue
                    if raw_area >= 0.50 * page_area or (overflows_page and raw_area >= 0.15 * page_area):
                        prose_rects = _get_prose_line_rects()
                        if prose_rects is None:
                            if raw_area >= 0.75 * page_area:
                                continue
                        else:
                            covered_prose = sum(
                                1
                                for lr in prose_rects
                                if not (lr & inter).is_empty
                                and (lr & inter).width >= 15.0
                                and (lr & inter).height >= 0.5 * lr.height
                            )
                            if covered_prose >= 2:
                                continue
            ar = rect.width / max(1e-6, rect.height)
            if ar >= 8.0:
                orient = 'H'
            elif ar <= 1/8.0:
                orient = 'V'
            else:
                orient = 'O'
            out.append(DrawItem(rect=rect, orient=orient))
    except Exception as e:
        page_no = getattr(page, "number", None)
        extra = {'stage': 'collect_draw_items'}
        if isinstance(page_no, int):
            extra['page'] = page_no + 1
        logger.warning(f"Failed to collect drawings: {e}", extra=extra)
    return out


# ============================================================================
# 文本行收集
# ============================================================================

def collect_text_lines(dict_data: Dict) -> List[Tuple["fitz.Rect", float, str]]:
    """
    从页面字典中收集行级文本条目。

    Args:
        dict_data: page.get_text("dict") 返回的字典

    Returns:
        (bbox, font_size_estimate, text) 元组列表
    """
    if fitz is None:
        return []

    out: List[Tuple[fitz.Rect, float, str]] = []
    for blk in dict_data.get("blocks", []):
        if blk.get("type", 0) != 0:
            continue
        for ln in blk.get("lines", []):
            bbox = fitz.Rect(*(ln.get("bbox", [0, 0, 0, 0])))
            text = "".join(sp.get("text", "") for sp in ln.get("spans", []))
            # 通过行中最大 span 大小估计字号（回退 10）
            sizes = [float(sp.get("size", 10.0)) for sp in ln.get("spans", []) if "size" in sp]
            size_est = max(sizes) if sizes else 10.0
            out.append((bbox, size_est, text))
    return out


# ============================================================================
# 图注文本检测
# ============================================================================

def is_caption_text(
    text: str,
    kind: str = 'figure',
    strict: bool = True
) -> bool:
    """
    判断文本是否看起来像图注（而非正文）。

    Args:
        text: 文本内容
        kind: 'figure' 或 'table'
        strict: 是否使用严格模式

    Returns:
        是否像图注
    """
    text_lower = text.lower().strip()

    if kind == 'figure':
        # Figure 图注模式
        patterns = [
            r'^(figure|fig\.?|图|附图)\s*',
            r'^extended\s+data\s+figure',
            r'^supplementary\s+(figure|fig)',
        ]
    else:
        # Table 表注模式
        patterns = [
            r'^(table|tab\.?|表)\s*',
            r'^extended\s+data\s+table',
            r'^supplementary\s+table',
        ]

    for pat in patterns:
        if re.match(pat, text_lower):
            return True

    return False


# ============================================================================
# 文档行高估计
# ============================================================================

def estimate_document_line_metrics(
    doc: "fitz.Document",
    sample_pages: int = 5,
    debug: bool = False
) -> Dict[str, float]:
    """
    估计文档的典型行高和字号。

    Args:
        doc: PyMuPDF 文档对象
        sample_pages: 采样页数
        debug: 是否输出调试信息

    Returns:
        包含 'typical_line_height', 'typical_font_size' 等的字典
    """
    if fitz is None:
        return {
            'typical_line_height': 12.0,
            'typical_font_size': 10.0,
            'typical_line_gap': 2.0,
        }

    line_heights: List[float] = []
    font_sizes: List[float] = []

    num_pages = min(sample_pages, len(doc))
    for pno in range(num_pages):
        page = doc[pno]
        dict_data = page.get_text("dict")

        for blk in dict_data.get("blocks", []):
            if blk.get("type", 0) != 0:
                continue

            lines = blk.get("lines", [])
            for i, ln in enumerate(lines):
                # 收集字号
                for sp in ln.get("spans", []):
                    size = sp.get("size", 0)
                    if 6 <= size <= 20:
                        font_sizes.append(size)

                # 计算行高（与前一行的间距）
                if i > 0:
                    prev_ln = lines[i - 1]
                    curr_y0 = ln.get("bbox", [0, 0, 0, 0])[1]
                    prev_y1 = prev_ln.get("bbox", [0, 0, 0, 0])[3]
                    gap = curr_y0 - prev_y1
                    height = ln.get("bbox", [0, 0, 0, 0])[3] - ln.get("bbox", [0, 0, 0, 0])[1]
                    if 0 < gap < 30 and 6 < height < 30:
                        line_heights.append(height + gap)

    typical_font_size = sum(font_sizes) / len(font_sizes) if font_sizes else 10.0
    typical_line_height = sum(line_heights) / len(line_heights) if line_heights else 12.0
    typical_line_gap = max(0.0, typical_line_height - typical_font_size)

    if debug:
        print(f"[DEBUG] Estimated metrics: font={typical_font_size:.1f}pt, "
              f"line_h={typical_line_height:.1f}pt, gap={typical_line_gap:.1f}pt")

    return {
        'typical_line_height': typical_line_height,
        'typical_font_size': typical_font_size,
        'typical_line_gap': typical_line_gap,
    }


# ============================================================================
# 列峰值估计（用于表格检测）
# ============================================================================

def estimate_column_peaks(
    clip: "fitz.Rect",
    text_lines: List[Tuple["fitz.Rect", float, str]],
    bin_width: float = 5.0
) -> int:
    """
    估计裁剪区域内的列数（通过文本行左边界的峰值）。

    用于检测表格结构。

    Args:
        clip: 裁剪区域
        text_lines: 文本行列表
        bin_width: 分箱宽度

    Returns:
        估计的列数
    """
    if fitz is None or not text_lines:
        return 0

    # 收集裁剪区域内的文本行左边界
    x_positions: List[float] = []
    for bbox, _, _ in text_lines:
        if bbox.intersects(clip):
            x_positions.append(bbox.x0)

    if not x_positions:
        return 0

    # 简单的峰值检测：统计不同 x 位置的分布
    min_x = min(x_positions)
    max_x = max(x_positions)
    if max_x - min_x < bin_width:
        return 1

    # 分箱统计
    num_bins = int((max_x - min_x) / bin_width) + 1
    bins = [0] * num_bins
    for x in x_positions:
        bin_idx = min(int((x - min_x) / bin_width), num_bins - 1)
        bins[bin_idx] += 1

    # 计算峰值数量（简化版：计算超过平均值的分箱数）
    avg = sum(bins) / len(bins) if bins else 0
    peaks = sum(1 for b in bins if b > avg * 0.5)

    return peaks


# ============================================================================
# 线密度计算（用于表格检测）
# ============================================================================

def line_density(
    clip: "fitz.Rect",
    draw_items: List[DrawItem]
) -> float:
    """
    计算裁剪区域内的线条密度。

    用于检测表格（表格通常有更多水平和垂直线条）。

    Args:
        clip: 裁剪区域
        draw_items: 绘图项列表

    Returns:
        线密度值（0.0~1.0）
    """
    if fitz is None or not draw_items:
        return 0.0

    h_count = 0
    v_count = 0

    for item in draw_items:
        if item.rect.intersects(clip):
            if item.orient == 'H':
                h_count += 1
            elif item.orient == 'V':
                v_count += 1

    # 归一化
    total = h_count + v_count
    if total == 0:
        return 0.0

    # 线密度 = 线条数 / 区域面积 * 1000（归一化）
    area = max(1.0, clip.width * clip.height)
    density = total / area * 1000

    return min(1.0, density)


# ============================================================================
# 段落比例计算
# ============================================================================

def paragraph_ratio(
    clip: "fitz.Rect",
    text_lines: List[Tuple["fitz.Rect", float, str]],
    width_threshold_ratio: float = 0.5
) -> float:
    """
    计算裁剪区域内"段落级"文本行的占比。

    段落级文本行指宽度超过裁剪区域一定比例的行。

    Args:
        clip: 裁剪区域
        text_lines: 文本行列表
        width_threshold_ratio: 宽度阈值比例

    Returns:
        段落比例（0.0~1.0）
    """
    if fitz is None or not text_lines:
        return 0.0

    width_threshold = clip.width * width_threshold_ratio
    total_in_clip = 0
    wide_count = 0

    for bbox, _, text in text_lines:
        if bbox.intersects(clip) and len(text.strip()) > 5:
            total_in_clip += 1
            if bbox.width >= width_threshold:
                wide_count += 1

    if total_in_clip == 0:
        return 0.0

    return wide_count / total_in_clip


# ============================================================================
# Rect 工具函数
# ============================================================================

def rect_to_list(r: "fitz.Rect") -> List[float]:
    """将 fitz.Rect 转换为列表 [x0, y0, x1, y1]"""
    return [round(float(r.x0), 1), round(float(r.y0), 1),
            round(float(r.x1), 1), round(float(r.y1), 1)]


# ============================================================================
# 向后兼容别名
# ============================================================================

# 保持与旧代码的兼容性（内部函数名以下划线开头）
_collect_text_lines = collect_text_lines
_is_caption_text = is_caption_text
_estimate_document_line_metrics = estimate_document_line_metrics
_estimate_column_peaks = estimate_column_peaks
_line_density = line_density
_paragraph_ratio = paragraph_ratio
_rect_to_list = rect_to_list
