#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Text-block and column-aware crop boundary limiting."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

try:
    import fitz
except ImportError:
    fitz = None  # type: ignore

from .direction import captions_share_column
from .models import DrawItem
from .text_trim import is_author_contact_text


def limit_clip_by_text_blocks(
    clip: Any,
    caption_rect: Any,
    direction: str,
    text_block_rects: List[Any],
    *,
    gap: float = 6.0,
    min_height: float = 40.0,
    min_near_distance: float = 80.0,
) -> Any:
    """
    使用远离当前 caption 一侧的正文/标题文本块限制 baseline 高度。

    baseline 由 caption + 固定 clip_height 生成时，容易越过目标图表后继续吞入
    下一节标题、正文段落或下一张表的 caption。相邻 caption 限制只能处理已识别为
    Figure/Table caption 的块；这里补充普通版式文本块边界。

    只收紧远离 caption 的一侧：
    - direction == below：目标在 caption 下方，限制 clip.y1
    - direction == above：目标在 caption 上方，限制 clip.y0

    min_near_distance 用来跳过 caption 附近的目标图表文本行/表格行带，避免把真实内容
    当作边界；min_height 防止裁剪窗口被压得过小。
    """
    if fitz is None or not text_block_rects:
        return clip

    def _rect(item: Any) -> Any:
        return getattr(item, "bbox", item)

    def _text(item: Any) -> str:
        units = getattr(item, "units", None) or []
        if units:
            return " ".join((getattr(u, "text", "") or "").strip() for u in units).strip()
        return ""

    def _block_type(item: Any) -> str:
        return getattr(item, "block_type", "") or ""

    caption_center = (caption_rect.x0 + caption_rect.x1) / 2.0
    clip_center = (clip.x0 + clip.x1) / 2.0
    caption_column_guess = 0 if caption_center <= clip_center else 1
    caption_is_narrow = caption_rect.width <= clip.width * 0.65
    column_band_pad = max(24.0, min(72.0, caption_rect.width * 0.35))
    caption_band_x0 = max(clip.x0, caption_rect.x0 - column_band_pad)
    caption_band_x1 = min(clip.x1, caption_rect.x1 + column_band_pad)

    def _item_column(item: Any) -> Optional[int]:
        column = getattr(item, "column", None)
        if isinstance(column, int):
            return column
        units = getattr(item, "units", None) or []
        unit_columns = {
            getattr(unit, "column", None)
            for unit in units
            if isinstance(getattr(unit, "column", None), int)
        }
        if len(unit_columns) == 1:
            return next(iter(unit_columns))
        return None

    def _shares_caption_column(item: Any) -> bool:
        if not caption_is_narrow:
            return True

        item_column = _item_column(item)
        if item_column in (0, 1):
            return item_column == caption_column_guess
        if item_column == -1:
            return True

        r = _rect(item)
        overlap = min(r.x1, caption_band_x1) - max(r.x0, caption_band_x0)
        if overlap > 0:
            return True
        return r.x0 <= caption_center <= r.x1

    def _looks_like_content_block(item: Any) -> bool:
        r = _rect(item)
        text = _text(item)
        words = text.split()
        word_count = len(words)
        width_ratio = r.width / max(1.0, clip.width)
        numeric_count = len(re.findall(r"\d+(?:\.\d+)?%?|[-–]|/", text))
        has_sentence_end = bool(re.search(r"[.!?。！？；;:,，]$", text.strip()))
        block_type = _block_type(item)
        if not text and not block_type:
            return False

        # 表格/图内部的行带常表现为较短、较窄、多数字或无句末标点；
        # layout_model 可能把表头误标成 title_h3，因此短标题也先作为内容簇保护，
        # 后续遇到远端正文/章节标题再收紧。
        if numeric_count >= 2:
            return True
        if word_count <= 10 and not has_sentence_end:
            return True
        if width_ratio <= 0.75 and word_count <= 16 and not has_sentence_end:
            return True
        if block_type.startswith("title_") and word_count <= 6:
            return True
        return False

    def _looks_like_blocker(item: Any) -> bool:
        r = _rect(item)
        text = _text(item)
        words = text.split()
        word_count = len(words)
        width_ratio = r.width / max(1.0, clip.width)
        numeric_count = len(re.findall(r"\d+(?:\.\d+)?%?|[-–]|/", text))
        block_type = _block_type(item)
        if not text and not block_type:
            return True
        if is_author_contact_text(text):
            return True
        if numeric_count >= 2 and width_ratio <= 0.75:
            return False
        if block_type.startswith("title_") and not _looks_like_content_block(item):
            return True
        if width_ratio >= 0.55 and word_count >= 8:
            return True
        return False

    def _is_supported_short_title(candidates: List[Any], position: int) -> bool:
        item = candidates[position]
        if not _block_type(item).startswith("title_") or not _looks_like_content_block(item):
            return False
        current = _rect(item)
        nearby_short_titles = 0
        for other in candidates:
            if other is item or not _block_type(other).startswith("title_"):
                continue
            other_rect = _rect(other)
            vertical_gap = max(0.0, current.y0 - other_rect.y1, other_rect.y0 - current.y1)
            if vertical_gap <= max(60.0, min_near_distance) and _looks_like_content_block(other):
                nearby_short_titles += 1
        if nearby_short_titles >= 2:
            return True
        # 远侧紧跟正文的标题是章节边界，不能由近侧上一张表的数字支撑。
        if position + 1 < len(candidates) and _looks_like_blocker(candidates[position + 1]):
            return False
        # 表头可能位于内容簇任一端；两种方向均检查邻近两侧，距离不得为负。
        supporting_candidates = (candidates[max(0, position - 2):position]
                                 + candidates[position + 1:position + 3])
        for future in supporting_candidates:
            future_rect = _rect(future)
            distance = max(0.0, future_rect.y0 - current.y1, current.y0 - future_rect.y1)
            if distance > min_near_distance:
                continue
            if (
                not _block_type(future).startswith("title_")
                and _looks_like_content_block(future)
                and not _looks_like_blocker(future)
            ):
                return True
        return False

    def _is_degenerate_ocr_block(item: Any) -> bool:
        r = _rect(item)
        text = _text(item)
        if len(text.split()) != 1:
            return False
        if r.width <= 0:
            return True
        # 竖线/边框被 OCR 误读成的单字长条（PARADISE p2 的 'l'：10×52pt）
        # 既不是内容也不是标题，不得作为 baseline 的正文边界。
        return r.height > 2.5 * r.width and r.height >= 30.0

    if direction == "below":
        candidates = [
            item for item in text_block_rects
            if _rect(item).y0 > clip.y0 and _rect(item).y0 < clip.y1 and _shares_caption_column(item)
            and not _is_degenerate_ocr_block(item)
        ]
        candidates.sort(key=lambda item: _rect(item).y0)
        blocker = None
        for position, item in enumerate(candidates):
            r = _rect(item)
            if r.y0 < caption_rect.y1 + min_near_distance:
                continue
            if _block_type(item).startswith("title_") and not _is_supported_short_title(candidates, position):
                blocker = r
                break
            if _looks_like_content_block(item) and not _looks_like_blocker(item):
                continue
            if _looks_like_blocker(item):
                blocker = r
                break
        if blocker is None:
            return clip
        limited = fitz.Rect(clip.x0, clip.y0, clip.x1, blocker.y0 - gap)
    elif direction == "above":
        candidates = [
            item for item in text_block_rects
            if _rect(item).y1 > clip.y0 and _rect(item).y1 < clip.y1 and _shares_caption_column(item)
            and not _is_degenerate_ocr_block(item)
        ]
        candidates.sort(key=lambda item: _rect(item).y1, reverse=True)
        blocker = None
        for position, item in enumerate(candidates):
            r = _rect(item)
            if r.y1 > caption_rect.y0 - min_near_distance:
                continue
            if _block_type(item).startswith("title_") and not _is_supported_short_title(candidates, position):
                blocker = r
                break
            if _looks_like_content_block(item) and not _looks_like_blocker(item):
                continue
            if _looks_like_blocker(item):
                blocker = r
                break
        if blocker is None:
            return clip
        limited = fitz.Rect(clip.x0, blocker.y1 + gap, clip.x1, clip.y1)
    else:
        return clip

    if limited.height < min_height:
        return clip
    return limited

def limit_clip_by_neighbor_captions(
    clip: Any,
    caption_rect: Any,
    direction: str,
    neighbor_caption_rects: List[Any],
    *,
    gap: float = 6.0,
    min_height: float = 40.0,
    min_width: float = 40.0,
) -> Any:
    """
    使用同页相邻 caption 限制裁剪窗口。

    连续 Figure/Table 场景中，baseline 窗口可能越过上一条或下一条 caption，
    把相邻图表也截入当前结果。竖直方向只收紧远离当前 caption 的一侧；
    左右并列的独立编号 caption 还会在中点处拆开 x 范围。
    """
    if fitz is None or not neighbor_caption_rects:
        return clip

    limited = fitz.Rect(clip)

    # 纵向边界只由同栏题注给出：双栏页面上邻栏题注在纵向上同样可能位于
    # 当前题注同侧，不加栏位检查会把本栏 clip 从邻栏题注处截断
    # （实测 240→318，丢掉 78pt 图形内容）。
    column_neighbors = [
        r for r in neighbor_caption_rects if captions_share_column(r, caption_rect)
    ]

    if direction == "above":
        previous_caps = [r for r in column_neighbors if r.y1 <= caption_rect.y0]
        if previous_caps:
            nearest_prev = max(previous_caps, key=lambda r: r.y1)
            candidate = fitz.Rect(
                limited.x0, max(limited.y0, nearest_prev.y1 + gap), limited.x1, limited.y1
            )
            if candidate.height >= min_height:
                limited = candidate
    elif direction == "below":
        next_caps = [r for r in column_neighbors if r.y0 >= caption_rect.y1]
        if next_caps:
            nearest_next = min(next_caps, key=lambda r: r.y0)
            candidate = fitz.Rect(
                limited.x0, limited.y0, limited.x1, min(limited.y1, nearest_next.y0 - gap)
            )
            if candidate.height >= min_height:
                limited = candidate

    x0, x1 = limited.x0, limited.x1
    for neighbor in neighbor_caption_rects:
        y_overlap = min(caption_rect.y1, neighbor.y1) - max(caption_rect.y0, neighbor.y0)
        min_h = min(caption_rect.height, neighbor.height)
        if min_h <= 0 or y_overlap < 0.45 * min_h:
            continue
        if neighbor.x0 >= caption_rect.x1 - 2.0:
            x1 = min(x1, 0.5 * (caption_rect.x1 + neighbor.x0))
        elif neighbor.x1 <= caption_rect.x0 + 2.0:
            x0 = max(x0, 0.5 * (neighbor.x1 + caption_rect.x0))

    if x1 - x0 >= min_width and x1 - x0 < limited.width - 1.0:
        limited = fitz.Rect(x0, limited.y0, x1, limited.y1)

    return limited

def limit_clip_for_wrapped_side_text(
    clip: Any,
    caption_rect: Any,
    direction: str,
    page_rect: Any,
    text_lines: Optional[List[Tuple[Any, float, str]]] = None,
    *,
    object_rects: Optional[List[Any]] = None,
    gap: float = 4.0,
    layout_model: Optional[Any] = None,
    page_num: int = 0,
) -> Any:
    """单栏或混排页内，为 wrapfigure / wraptable 收窄横向边界以避开伴随正文。

    当窄题注靠左或靠右，且其对侧在同一纵向带内存在连续多行对齐的伴随正文
    （且无跨界图形/表格对象穿过间隙）时，先将基础裁剪框横向收敛到正文内缘，
    防止 Phase A 垂直裁切被另一侧正文误阻挡，或最终截图吞入伴随正文。

    标准双栏页（`layout_model.num_columns >= 2` 且本页存在真实左右双栏文本）
    由后续 `refine_clip_x_range` 负责按栏收窄，跳过本函数以免提前缩窄 `base_clip`
    导致 Phase A `trim_clip_head_by_text_v2` 误把单栏富文本图内部文字当作通栏正文裁掉。
    """
    if (
        fitz is None
        or clip is None
        or caption_rect is None
        or page_rect is None
        or page_rect.width <= 1
        or not text_lines
    ):
        return clip

    if (
        layout_model is not None
        and getattr(layout_model, "num_columns", 1) >= 2
        and _page_has_two_column_text(layout_model, page_num, float(page_rect.width))
    ):
        return clip

    page_w = float(page_rect.width)
    if caption_rect.width >= page_w * 0.50 or clip.width <= caption_rect.width + 20.0:
        return clip

    page_mid = (page_rect.x0 + page_rect.x1) / 2.0
    cap_cx = (caption_rect.x0 + caption_rect.x1) / 2.0
    if caption_rect.x1 < page_rect.x0 + page_w * 0.58 and cap_cx < page_mid - page_w * 0.06:
        side = "left"
    elif caption_rect.x0 > page_rect.x0 + page_w * 0.42 and cap_cx > page_mid + page_w * 0.06:
        side = "right"
    else:
        return clip

    if direction == "above":
        band_y0 = max(float(clip.y0), float(caption_rect.y0) - 220.0)
        band_y1 = min(float(page_rect.y1), float(caption_rect.y1) + 20.0)
    elif direction == "below":
        band_y0 = max(float(page_rect.y0), float(caption_rect.y0) - 20.0)
        band_y1 = min(float(clip.y1), float(caption_rect.y1) + 220.0)
    else:
        return clip

    min_prose_w = page_w * 0.22
    prose_lines: List[Any] = []
    for raw_rect, _fs, text in text_lines:
        if raw_rect is None:
            continue
        txt = (text or "").strip()
        if not txt:
            continue
        lr = fitz.Rect(raw_rect)
        if lr.width < min_prose_w or lr.height <= 0:
            continue
        if (lr & caption_rect).get_area() > 0:
            continue
        # 跳过显式独立题注行（带冒号/竖线或较短），但不跳过以 "Table 7. The ..." 开头的长正文引用行
        if re.match(r"^\s*(?:Figure|Fig\.?|Table|Tab\.?|图|表)\s+\S+\s*[:：|]", txt, re.I):
            continue
        band_ov = min(lr.y1, band_y1) - max(lr.y0, band_y0)
        if band_ov < max(2.0, lr.height * 0.5):
            continue
        if side == "left":
            if lr.x0 < caption_rect.x1 + 4.0:
                continue
        else:
            if lr.x1 > caption_rect.x0 - 4.0:
                continue
        words = re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", txt)
        alpha_words = sum(1 for w in words if re.search(r"[A-Za-z\u4e00-\u9fff]", w))
        if len(words) < 5 and len(txt) < 12:
            continue
        if alpha_words < 4 and len(re.findall(r"[\u4e00-\u9fff]", txt)) < 8:
            continue
        prose_lines.append(lr)

    if len(prose_lines) < 3:
        return clip

    aligned: List[Any] = []
    if side == "left":
        for anchor in sorted(float(r.x0) for r in prose_lines):
            cluster = [r for r in prose_lines if anchor - 2.0 <= float(r.x0) <= anchor + 14.0]
            if len(cluster) >= 3:
                aligned = cluster
                break
    else:
        for anchor in sorted((float(r.x1) for r in prose_lines), reverse=True):
            cluster = [r for r in prose_lines if anchor - 14.0 <= float(r.x1) <= anchor + 2.0]
            if len(cluster) >= 3:
                aligned = cluster
                break

    if len(aligned) < 3:
        return clip
    # 至少有 2 行对齐伴随正文实际落入当前裁剪框纵向范围内
    in_clip_count = sum(
        1 for r in aligned
        if min(float(r.y1), float(clip.y1)) - max(float(r.y0), float(clip.y0)) >= max(2.0, float(r.height) * 0.5)
    )
    if in_clip_count < 2:
        return clip
    prose_y0 = min(float(r.y0) for r in aligned)
    prose_y1 = max(float(r.y1) for r in aligned)
    if prose_y1 - prose_y0 < 24.0:
        return clip

    prose_edge = (
        min(float(r.x0) for r in aligned)
        if side == "left"
        else max(float(r.x1) for r in aligned)
    )

    # 若有实质图形/横线在伴随正文纵向范围内横跨题注侧与正文侧，则属通栏内容，不收窄
    for obj in object_rects or []:
        if obj is None:
            continue
        r = fitz.Rect(obj)
        if r.width <= 0 or r.height <= 0 or r.width >= page_w * 0.90:
            continue
        if min(r.y1, prose_y1) - max(r.y0, prose_y0) <= 2.0:
            continue
        if side == "left" and r.x0 < caption_rect.x1 - 4.0 and r.x1 > prose_edge + 4.0:
            return clip
        if side == "right" and r.x1 > caption_rect.x0 + 4.0 and r.x0 < prose_edge - 4.0:
            return clip

    if side == "left":
        new_x1 = min(float(clip.x1), prose_edge - gap)
        if new_x1 < float(caption_rect.x1) + 2.0 or new_x1 - float(clip.x0) < 40.0:
            return clip
        return fitz.Rect(clip.x0, clip.y0, new_x1, clip.y1)

    new_x0 = max(float(clip.x0), prose_edge + gap)
    if new_x0 > float(caption_rect.x0) - 2.0 or float(clip.x1) - new_x0 < 40.0:
        return clip
    return fitz.Rect(new_x0, clip.y0, clip.x1, clip.y1)


def _dominant_edge(values: List[float]) -> Optional[float]:
    """一列坐标里出现最多的取值（按 1pt 归并），至少出现 3 次；并列取较小坐标。

    同一栏的正文行起点相同，图内标签与越界行的起点各行其是：取众数不会被单个外凸元素带偏。
    """
    if len(values) < 3:
        return None
    counts: Dict[float, int] = {}
    for value in values:
        key = round(value)
        counts[key] = counts.get(key, 0) + 1
    edge, count = max(counts.items(), key=lambda item: (item[1], -item[0]))
    return float(edge) if count >= 3 else None


def _actual_column_gutter(
    model: Any, page_num: int, page_width: float,
) -> Optional[Tuple[float, float]]:
    """从本页文本单元取实际的栏沟两缘：左栏正文右缘与右栏正文起点；证据不足返回 None。

    优先用较宽的正文行确定两栏行首，防止重复的短图内标签抢占众数。
    左栏取有正文支持的最远右缘；孤立的跨栏越界行不参与。
    栏位按双峰中线划分，左栏宽图里偏右的标签会被标成右栏；通栏行不参与。
    取值是否可信（是否落在按栏距估算的栏沟附近）由调用方判断。
    """
    units = (getattr(model, 'text_units', None) or {}).get(page_num) or []
    lines = [
        unit for unit in units
        if getattr(unit, 'column', -1) in (0, 1) and unit.bbox.width <= page_width * 0.62
    ]
    left = [unit for unit in lines if unit.column == 0]
    right = [unit for unit in lines if unit.column == 1]
    clusters = []
    for column in (left, right):
        body = [unit for unit in column if getattr(unit, "text_type", None) == "paragraph"]
        wide_body = [unit for unit in body if unit.bbox.width >= page_width * 0.18]
        for candidates in (wide_body, body, column):
            start = _dominant_edge([unit.bbox.x0 for unit in candidates])
            if start is not None:
                clusters.append([unit.bbox for unit in candidates if abs(unit.bbox.x0 - start) <= 3.0])
                break
        else:
            return None
    left, right = clusters
    # 众数簇内用真实坐标，不损失亚点精度
    right_start = min(rect.x0 for rect in right)
    left_ends = [rect.x1 for rect in left if rect.x1 < right_start]
    if len(left_ends) < 3 or len(left) - len(left_ends) > 1:
        return None
    return max(left_ends), right_start


def _page_has_two_column_text(model: Any, page_num: int, page_width: float) -> bool:
    """本页是否有左右两栏的窄行（各至少 3 行）。

    版式模型的双栏结论是文档级的：正文到后面才分栏、或单栏正文后接双栏参考文献的文档里，
    前面的单栏页没有这样的行，不能按别的页的栏沟收窄这一页的图。
    """
    units = (getattr(model, 'text_units', None) or {}).get(page_num) or []
    counts = [0, 0]
    for unit in units:
        column = getattr(unit, 'column', -1)
        if column in (0, 1) and unit.bbox.width <= page_width * 0.62:
            counts[column] += 1
    return counts[0] >= 3 and counts[1] >= 3


def refine_clip_x_range(
    clip: Any,
    caption_rect: Any,
    direction: str,
    image_rects: List[Any],
    vector_rects: List[Any],
    page_rect: Any,
    layout_model: Optional[Any] = None,
    page_num: int = 0,
    *,
    x_margin: float = 15.0,
    min_width_ratio: float = 0.25,
    debug: bool = False,
    text_lines: Optional[List] = None,
    infer_columns: bool = True,
    ink_probe: Optional[Any] = None,
) -> Any:
    """
    根据图注所在列和对象边界框缩小裁剪区域的 x 方向范围。

    解决双栏/半栏场景下截取全页宽度导致混入另一栏正文的问题。

    策略：
    1. 如果有版式模型且检测到双栏，使用栏边界缩小 x 范围；题注或图的内容伸进左右
       两栏（通栏图表）时不按栏收窄，朝向栏沟一侧的余量不越过栏沟
    2. 根据图注 x 位置确定所属列；图的内容越过页面中线时不按题注位置收窄
    3. 筛选在裁剪区域 y 范围内的对象，用其 x union 缩小范围
    4. 确保 x 范围不小于页面宽度的 min_width_ratio

    Args:
        clip: 当前裁剪区域 (fitz.Rect)
        caption_rect: 图注边界框
        direction: 方向 ('above' | 'below')
        image_rects: 图像边界框列表
        vector_rects: 矢量对象边界框列表
        page_rect: 页面边界框
        layout_model: 版式模型（可选）
        page_num: 页码（0-based）
        x_margin: x 方向额外 padding（pt）
        min_width_ratio: 最小宽度比（相对于页面宽度）
        debug: 调试输出

    Returns:
        调整 x 范围后的裁剪区域
    """
    if fitz is None:
        return clip

    page_width = page_rect.width
    min_width = page_width * min_width_ratio

    x_left = clip.x0
    x_right = clip.x1

    def _has_trustworthy_column_geometry(model: Any) -> bool:
        column_gap = float(getattr(model, 'column_gap', 0.0) or 0.0)
        if column_gap <= 0 or column_gap > 0.30 * page_width:
            return False

        margin_left = float(getattr(model, 'margin_left', page_rect.x0) or page_rect.x0)
        margin_right = float(getattr(model, 'margin_right', page_rect.x1) or page_rect.x1)
        page_aligned_margins = (
            abs(margin_left - page_rect.x0) <= 2.0
            and abs(margin_right - page_rect.x1) <= 2.0
        )
        if page_aligned_margins and column_gap > 0.25 * page_width:
            return False

        col_width = (page_width - column_gap) / 2.0
        return col_width >= page_width * 0.20

    page_center = page_rect.x0 + page_width / 2
    caption_center = (caption_rect.x0 + caption_rect.x1) / 2
    # 通栏图表的题注向左右两栏各伸进去一段，单栏题注不可能伸进另一栏。只按题注中心偏向
    # 中线哪一侧定栏位，中心偏 1pt 就会把通栏图截成半幅。
    span_reach = max(6.0, page_width * 0.04)

    def _band_objects() -> List[Any]:
        """与当前裁剪框纵向重叠的位图与矢量对象。

        横贯页面的细线是分隔线而不是图的内容，不计入。同高度并排的邻栏图
        各自独立，不能先做全局 union 再判跨栏，否则两张半栏图会被当成通栏。
        """
        return [
            r for r in image_rects + vector_rects
            if r.height >= 1.5 and r.width > 0 and (r & clip).height >= 0.3 * r.height
        ]

    def _content_reaches_far_side(side: str, split_x: float, far_edge: float) -> bool:
        """是否存在从题注所在一侧越过 far_edge 伸进另一侧的单个原生对象。

        题注只说明它自己有多宽：短题注、靠左（靠右）的题注配通栏图时，题注的横向
        位置不代表内容范围，按题注位置收窄会把图截成半幅。对象须从题注所在一侧
        延伸过去，整体落在另一侧的对象（邻栏里没有题注的内容）不算。
        """
        for extent in _band_objects():
            if side == "left":
                if extent.x0 < split_x and extent.x1 > far_edge + span_reach:
                    return True
            elif extent.x1 > split_x and extent.x0 < far_edge - span_reach:
                return True
        return False

    content_spans = False
    # 策略 1 一旦按实测栏沟收窄过，策略 2 不得再用页面中线二次裁切：
    # 版心/栏宽不等（ADJ-017）时栏沟不在页面正中，中线裁切会把整栏切掉。
    column_geometry_applied = False

    # 策略1：版式模型双栏检测。只用于本页确有两栏文字的页；单栏页走下面按页面中线的判断
    if (
        infer_columns
        and layout_model is not None
        and layout_model.num_columns >= 2
        and _has_trustworthy_column_geometry(layout_model)
        and _page_has_two_column_text(layout_model, page_num, page_width)
    ):
        column_gap = layout_model.column_gap if hasattr(layout_model, 'column_gap') else 20.0
        left_end = page_center - column_gap / 2      # 左栏文字右缘
        right_start = page_center + column_gap / 2   # 右栏文字起点
        # 有本页文本单元时取实际的栏沟两缘：版心不在页面正中时，按栏距估算的栏沟会偏到
        # 邻栏文字上。实测值须落在估算的栏沟附近才采用，离谱的取值（整栏是图）不可信
        actual_gutter = _actual_column_gutter(layout_model, page_num, page_width)
        tolerance = page_width * 0.12
        if actual_gutter is not None and (
            abs(actual_gutter[0] - left_end) <= tolerance
            and abs(actual_gutter[1] - right_start) <= tolerance
        ):
            left_end, right_start = actual_gutter
        caption_spans_columns = (
            caption_rect.x0 < left_end - span_reach
            and caption_rect.x1 > right_start + span_reach
        )
        # 左右栏以栏沟中点为界，版心不在页面正中时它不等于页面中线
        split_x = (left_end + right_start) / 2
        caption_side = "left" if caption_center < split_x else "right"
        content_spans = caption_spans_columns or _content_reaches_far_side(
            caption_side, split_x,
            right_start if caption_side == "left" else left_end,
        )

        if content_spans:
            if debug:
                print("Column clamp skipped: caption or content spans both columns")
        elif caption_side == "left":
            col_left = getattr(layout_model, 'margin_left', None)
            if col_left is None:
                col_left = page_rect.x0 + 30
            x_left = max(x_left, float(col_left) - x_margin)
            # 外扩余量不得越过栏沟伸进邻栏文字
            x_right = min(x_right, left_end + x_margin, right_start - 2.0)
            column_geometry_applied = True
        else:
            col_right = getattr(layout_model, 'margin_right', None)
            if col_right is None:
                col_right = page_rect.x1 - 30
            x_left = max(x_left, right_start - x_margin, left_end + 2.0)
            x_right = min(x_right, float(col_right) + x_margin)
            column_geometry_applied = True
    else:
        # 单栏文档或栏位几何不可信：以页面中线为界，内容越过中线伸进另一侧时同样不按题注收窄。
        # 细线表格横线/细线图（height < 1.5）或跨越中线的表格/文本行在 _band_objects 里
        # 被过滤掉了，这里在单栏分支补充同口径的跨中线检测，避免把跨栏细线表拦腰切半。
        def _thin_or_text_reaches_far_side(side: str) -> bool:
            for r in vector_rects:
                if r.height <= 0 or r.height >= 1.5 or r.width <= 0:
                    continue
                # 排除横贯整页的页眉/页脚分隔线（>= 90% 页宽），保留表格横线与细线图
                if r.width < page_width * 0.35 or r.width >= page_width * 0.90:
                    continue
                if (r & clip).height < 0.3 * r.height:
                    continue
                if side == "left" and r.x0 < page_center and r.x1 > page_center + span_reach:
                    return True
                if side == "right" and r.x1 > page_center and r.x0 < page_center - span_reach:
                    return True
            for rect, _size, text in text_lines or []:
                if not str(text).strip():
                    continue
                lr = fitz.Rect(rect)
                if lr.width <= 0 or lr.height <= 0 or (lr & clip).height < 0.5 * lr.height:
                    continue
                if side == "left" and lr.x0 < page_center and lr.x1 > page_center + span_reach:
                    return True
                if side == "right" and lr.x1 > page_center and lr.x0 < page_center - span_reach:
                    return True
            return False

        if caption_rect.x1 < page_center:
            content_spans = (
                _content_reaches_far_side("left", page_center, page_center)
                or _thin_or_text_reaches_far_side("left")
            )
        elif caption_rect.x0 > page_center:
            content_spans = (
                _content_reaches_far_side("right", page_center, page_center)
                or _thin_or_text_reaches_far_side("right")
            )

    def _band_has_native_evidence() -> bool:
        """裁剪带内是否存在原生对象/文本证据。

        有证据时「题注窄 = 内容与题注同栏」的假设仍有支撑；完全没有
        证据时该假设只剩题注自身宽度，不足以切掉半个图。
        """
        for r in image_rects + vector_rects:
            inter = r & clip
            if inter.width > 0 and inter.height >= 0.5 * r.height:
                return True
        for rect, _size, text in text_lines or []:
            if not str(text).strip():
                continue
            lr = fitz.Rect(rect)
            inter = lr & clip
            if inter.width > 0 and inter.height >= 0.5 * lr.height:
                return True
        return False

    def _far_side_has_ink(x0: float, x1: float) -> bool:
        """待切掉的一侧是否确有可见墨迹（文本行已遮罩）。

        扫描页的图形没有原生对象可作证，只剩像素。墨迹在场说明那一侧
        是图的一部分，题注短只是排版习惯（图宽于题注），不是栏界。
        """
        if ink_probe is None or x1 - x0 <= 1.0 or clip.height <= 1.0:
            return False
        try:
            return bool(ink_probe(fitz.Rect(x0, clip.y0, x1, clip.y1)))
        except Exception:
            return False

    # 策略2：根据图注 x 位置判断列归属；内容已越过中线时题注位置不代表内容范围
    caption_width = caption_rect.width
    if (
        infer_columns
        and caption_width > 0
        and caption_width < page_width * 0.6
        and not content_spans
        and not column_geometry_applied
    ):
        column_clamp_trusted = _band_has_native_evidence()
        if caption_rect.x1 < page_center:
            if x_right > page_center + 20 and not (
                not column_clamp_trusted and _far_side_has_ink(page_center - 5, x_right)
            ):
                x_right = min(x_right, page_center - 5)
        elif caption_rect.x0 > page_center:
            if x_left < page_center - 20 and not (
                not column_clamp_trusted and _far_side_has_ink(x_left, page_center + 5)
            ):
                x_left = max(x_left, page_center + 5)

    # 策略3：用裁剪区域 y 范围内的对象 x 边界缩小范围
    # 采样必须落在策略 1/2 已经收窄的横向范围内；用原始全宽 clip 采样时，
    # 邻栏对象会一起进来，被抵消后这一步恒等于不生效。
    probe_clip = fitz.Rect(x_left, clip.y0, x_right, clip.y1)
    objects_in_y = []
    for r in image_rects + vector_rects:
        inter = r & probe_clip
        if inter.width > 0 and inter.height > 0:
            y_overlap = inter.height / max(1.0, r.height)
            if y_overlap > 0.3:
                objects_in_y.append(r)

    # 图像/矢量列表可能只包含图的一部分（细柱、文字轴标签均可能不在其中）。
    # 水平收缩必须同时包含同一纵向区域的完整文字框，随后由像素裁剪去掉留白。
    for rect, _size, text in text_lines or []:
        if not text.strip():
            continue
        # 页外侧竖排出版水印不属于图；图内纵轴仍由其位于版心内区分。
        if rect.height > 3 * max(1.0, rect.width) and (
            rect.x1 < page_rect.x0 + 0.10 * page_width
            or rect.x0 > page_rect.x1 - 0.10 * page_width
        ):
            continue
        inter = rect & probe_clip
        if inter.width > 0 and inter.height >= 0.5 * rect.height:
            objects_in_y.append(rect)

    if len(objects_in_y) >= 1:
        obj_x0 = min(r.x0 for r in objects_in_y)
        obj_x1 = max(r.x1 for r in objects_in_y)

        obj_width = obj_x1 - obj_x0
        if obj_width > min_width and obj_width < (x_right - x_left) * 0.95:
            candidate_left = obj_x0 - x_margin
            candidate_right = obj_x1 + x_margin

            caption_in_candidate = (caption_rect.x0 >= candidate_left - x_margin and
                                     caption_rect.x1 <= candidate_right + x_margin)
            # 题注整体落在裁剪带纵向范围之外（表题注通常在表下方）时，横向
            # 收缩不可能切到题注，不应因为题注比内容宽就放弃按内容收缩。
            caption_outside_band = (
                float(caption_rect.y0) >= float(clip.y1) + 2.0
                or float(caption_rect.y1) <= float(clip.y0) - 2.0
            )
            if caption_in_candidate or caption_outside_band:
                x_left = max(x_left, candidate_left)
                x_right = min(x_right, candidate_right)

    # 确保最小宽度（不得反向扩出传入 clip 已确认的横向边界）
    effective_min_width = min(min_width, float(clip.width))
    new_width = x_right - x_left
    if new_width < effective_min_width:
        center_x = (x_left + x_right) / 2
        x_left = max(float(clip.x0), center_x - effective_min_width / 2)
        x_right = min(float(clip.x1), center_x + effective_min_width / 2)

    new_clip = fitz.Rect(x_left, clip.y0, x_right, clip.y1)

    new_clip = new_clip & page_rect
    if new_clip.width < effective_min_width or new_clip.height < 40:
        return clip

    return new_clip

def snap_clip_to_contained_text_lines(
    clip: Any,
    text_lines: Optional[List],
    caption_rect: Any,
    direction: str,
    *,
    max_grow: float = 6.0,
    min_inside_ratio: float = 0.5,
) -> Any:
    """把大半在框内、字形框只越出边缘几 pt 的文本行完整收回框内。

    字形/OCR 行框比可见墨迹大（扫描件常见 1-2pt），autocrop 贴墨裁切
    会切掉这一点尾部并触发 text_crosses_clip_boundary 假性截断告警
    （PARADISE 扫描件 Figure 6：行底 436.0 对裁剪底 434.7）。只收回
    ≥min_inside_ratio 高度已在框内的行——大半在框外的是邻居内容，
    收进来即污染；越出超过 max_grow 的行说明内容真不匹配，同样保持
    原框。任何一侧都不越过题注边界。
    """
    if fitz is None or clip is None or clip.width <= 1 or clip.height <= 1:
        return clip
    new_x0, new_y0, new_x1, new_y1 = clip.x0, clip.y0, clip.x1, clip.y1
    for line_rect, _font_size, text in text_lines or []:
        if not (text or "").strip():
            continue
        r = fitz.Rect(line_rect)
        if r.width <= 0 or r.height <= 0:
            continue
        inter = r & clip
        if inter.is_empty or inter.width <= 0 or inter.height <= 0:
            continue
        if inter.height < min_inside_ratio * r.height:
            continue
        if r.x0 < clip.x0 - 0.5 and clip.x0 - r.x0 <= max_grow:
            new_x0 = min(new_x0, r.x0)
        if r.x1 > clip.x1 + 0.5 and r.x1 - clip.x1 <= max_grow:
            new_x1 = max(new_x1, r.x1)
        if r.y0 < clip.y0 - 0.5 and clip.y0 - r.y0 <= max_grow:
            new_y0 = min(new_y0, r.y0)
        if r.y1 > clip.y1 + 0.5 and r.y1 - clip.y1 <= max_grow:
            new_y1 = max(new_y1, r.y1)
    # 题注约束只限制外扩，不得反向收窄已有框。
    # 主链方向语义：above = 内容在题注上方（题注在框下方，限制 y1）；
    # below = 内容在题注下方（题注在框上方，限制 y0）。
    if caption_rect is not None:
        cap = fitz.Rect(caption_rect)
        if direction == "above":
            new_y1 = max(clip.y1, min(new_y1, cap.y0))
        elif direction == "below":
            new_y0 = min(clip.y0, max(new_y0, cap.y1))
    if (abs(new_x0 - clip.x0) < 0.01 and abs(new_y0 - clip.y0) < 0.01
            and abs(new_x1 - clip.x1) < 0.01 and abs(new_y1 - clip.y1) < 0.01):
        return clip
    return fitz.Rect(new_x0, new_y0, new_x1, new_y1)

def snap_clip_edges(
    clip: Any,
    draw_items: List["DrawItem"],
    *,
    snap_px: float = 14.0,
) -> Any:
    """
    将裁剪区域的上下边缘对齐到最近的水平线。

    Args:
        clip: 裁剪区域
        draw_items: 绘图元素列表
        snap_px: 对齐距离阈值（pt）

    Returns:
        对齐后的裁剪区域
    """
    if fitz is None:
        return clip

    top = clip.y0
    bottom = clip.y1
    best_top = top
    best_bot = bottom
    best_top_dist = snap_px + 1
    best_bot_dist = snap_px + 1

    for it in draw_items:
        if it.orient != 'H':
            continue
        y_mid = 0.5 * (it.rect.y0 + it.rect.y1)

        d_top = abs(y_mid - top)
        if d_top <= snap_px and d_top < best_top_dist:
            best_top_dist = d_top
            best_top = y_mid

        d_bot = abs(y_mid - bottom)
        if d_bot <= snap_px and d_bot < best_bot_dist:
            best_bot_dist = d_bot
            best_bot = y_mid

    if best_bot - best_top >= 40.0:
        return fitz.Rect(clip.x0, best_top, clip.x1, best_bot)
    return clip
