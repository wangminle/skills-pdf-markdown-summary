#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Table-specific crop refinement helpers."""

from __future__ import annotations

import math
import re
from typing import Any, List, Optional, Tuple

try:
    import fitz
except ImportError:
    fitz = None  # type: ignore

from .acceptance import looks_like_table_text, looks_like_questionnaire_rows


def table_remainder_is_open(final_clip: Any, baseline: Any, text_lines: List, direction: str) -> bool:
    """只在原始、邻题注约束后的窗口内检查余量，不使用整页恢复搜索区。"""
    if direction == "below" and baseline.y1 > final_clip.y1 + 36.0:
        remainder = fitz.Rect(final_clip.x0, final_clip.y1, final_clip.x1, baseline.y1)
    elif direction == "above" and final_clip.y0 > baseline.y0 + 36.0:
        remainder = fitz.Rect(final_clip.x0, baseline.y0, final_clip.x1, final_clip.y0)
    else:
        return False
    outside = [(rect, size, text) for rect, size, text in text_lines
               if text.strip() and (rect & remainder).width > 0
               and (rect & remainder).height >= rect.height * 0.5]
    if not outside:
        return False
    nearest = min(outside, key=lambda line: (
        line[0].y0 - final_clip.y1 if direction == "below"
        else final_clip.y0 - line[0].y1))
    rect, size, text = nearest
    gap = rect.y0 - final_clip.y1 if direction == "below" else final_clip.y0 - rect.y1
    if gap > max(18.0, size * 2.25):
        return False
    # A prose line between the crop and distant short equation lines is a
    # boundary, not evidence that this table continues through the paragraph.
    if (len(text.split()) >= 6 and text.strip().endswith(".")
            and not looks_like_questionnaire_rows(remainder, outside)):
        return False
    # 余量窗口常与同页矢量图的散点标签重叠（Kimi K3 Table 5 下方 Figure 13
    # 的轴刻度/图例全是 4-6pt 短行，短行占比判据把它们当表格行误报
    # table_band_open）。以已收录表格行的字号中位数为基准过滤明显更小/更大
    # 的行；表内无文本行（纯线表格）时不过滤，保持原行为。
    inner_sizes = sorted(
        size for rect, size, text in text_lines
        if (text or "").strip()
        and (rect & final_clip).width > 0 and (rect & final_clip).height > 0
    )
    if inner_sizes:
        median_size = inner_sizes[len(inner_sizes) // 2]
        text_lines = [
            (rect, size, text) for rect, size, text in text_lines
            if abs(size - median_size) <= 2.5
        ]
    return looks_like_table_text(remainder, text_lines, min_lines=3)


def _rendered_rule_rows(
    page: Any,
    render_clip: Any,
    *,
    scale: float = 4.0,
    dark_threshold: int = 80,
    min_dark_fraction: float = 0.35,
) -> List[int]:
    """返回 render_clip 内「横向长线」所在的渲染行号（空列表=无线）。

    近题注边与远侧边共用同一判据：整行暗像素占比 >= min_dark_fraction。
    """
    try:
        matrix = fitz.Matrix(scale, scale)
        raw_page = getattr(page, "raw", page)
        pix = raw_page.get_pixmap(matrix=matrix, clip=render_clip, alpha=False)
    except Exception:
        return []

    if pix.width <= 0 or pix.height <= 0:
        return []

    samples = memoryview(pix.samples)
    n = pix.n
    stride = pix.stride
    qualifying_rows: List[int] = []
    for y in range(pix.height):
        row = samples[y * stride:(y + 1) * stride]
        dark = 0
        for x in range(pix.width):
            off = x * n
            r = row[off]
            g = row[off + 1] if n > 1 else r
            b = row[off + 2] if n > 2 else r
            if (r + g + b) / 3.0 <= dark_threshold:
                dark += 1
        if dark / max(1.0, float(pix.width)) >= min_dark_fraction:
            qualifying_rows.append(y)
    return qualifying_rows


def expand_clip_to_rendered_horizontal_rule(
    clip: Any,
    page: Any,
    caption_rect: Any,
    direction: str,
    *,
    scale: float = 4.0,
    search_gap: float = 12.0,
    pad: float = 1.0,
    dark_threshold: int = 80,
    min_dark_fraction: float = 0.35,
) -> Any:
    """Expand the near caption edge to include a rendered horizontal table rule."""
    if fitz is None or clip.width <= 1 or clip.height <= 1:
        return clip

    page_rect = getattr(page, "rect", None)
    if page_rect is None:
        return clip

    if direction == "below":
        search_y0 = max(page_rect.y0, caption_rect.y1 + 0.25)
        search_y1 = min(page_rect.y1, clip.y0 + 1.5, caption_rect.y1 + search_gap)
    elif direction == "above":
        search_y0 = max(page_rect.y0, clip.y1 - 1.5, caption_rect.y0 - search_gap)
        search_y1 = min(page_rect.y1, caption_rect.y0 - 0.25)
    else:
        return clip

    if search_y1 <= search_y0:
        return clip

    render_clip = fitz.Rect(clip.x0, search_y0, clip.x1, search_y1) & page_rect
    if render_clip.width <= 1 or render_clip.height <= 0.5:
        return clip

    qualifying_rows = _rendered_rule_rows(
        page, render_clip, scale=scale,
        dark_threshold=dark_threshold, min_dark_fraction=min_dark_fraction,
    )
    if not qualifying_rows:
        return clip

    if direction == "below":
        rule_y = render_clip.y0 + min(qualifying_rows) / scale
        new_y0 = max(page_rect.y0, min(clip.y0, rule_y - pad))
        if new_y0 < clip.y0 - 0.25 and new_y0 > caption_rect.y1:
            return fitz.Rect(clip.x0, new_y0, clip.x1, clip.y1)
    else:
        rule_y = render_clip.y0 + max(qualifying_rows) / scale
        new_y1 = min(page_rect.y1, max(clip.y1, rule_y + pad))
        if new_y1 > clip.y1 + 0.25 and new_y1 < caption_rect.y0:
            return fitz.Rect(clip.x0, clip.y0, clip.x1, new_y1)

    return clip


def _is_wrapped_prose_tail(
    rect: Any,
    text: str,
    text_lines: List[Tuple[Any, float, str]],
    ref_width: float,
) -> bool:
    """判断单段短文本行是否为上方满宽正文段落的句末折行短尾行。"""
    txt = (text or "").strip()
    if not txt or ref_width <= 1.0:
        return False
    if float(rect.width) >= ref_width * 0.55:
        return False
    if not txt.rstrip().endswith((".", "。", "!", "?")):
        return False
    for prev_rect, _prev_fs, prev_text in text_lines or []:
        if prev_rect is None:
            continue
        ptxt = (prev_text or "").strip()
        if not ptxt or prev_rect.y1 > rect.y0 + 1.0:
            continue
        v_gap = float(rect.y0) - float(prev_rect.y1)
        if v_gap > max(6.0, float(rect.height) * 0.65):
            continue
        if abs(float(prev_rect.x0) - float(rect.x0)) > 4.0:
            continue
        if float(prev_rect.width) >= ref_width * 0.55 and len(ptxt.split()) >= 10:
            return True
    return False


def _is_runin_prose_two_cell_row(
    distinct_cells: List[Tuple[Any, str]],
    row_text: str,
) -> bool:
    """判断同行两段文本是否为「粗体行内小标题 + 长正文首句」（而非表格行）。"""
    if len(distinct_cells) != 2:
        return False
    cell_gap = float(distinct_cells[1][0].x0) - float(distinct_cells[0][0].x1)
    word_count = len(row_text.split())
    numeric_count = len(re.findall(r"\d+(?:\.\d+)?%?", row_text))
    second_words = len(distinct_cells[1][1].split())
    return (
        cell_gap <= 18.0
        and word_count >= 9
        and numeric_count <= 1
        and (
            second_words >= 6
            or row_text.rstrip().endswith(("-", ".", "。", ",", ";", "；"))
        )
    )


def refine_clip_to_table_band(
    clip: Any,
    caption_rect: Any,
    text_lines: List[Tuple[Any, float, str]],
    direction: str,
    *,
    typical_line_h: Optional[float] = None,
    min_cells_per_row: int = 2,
    pad: float = 6.0,
) -> Tuple[Any, bool]:
    """从图注一侧识别连续多单元格行带，并收紧表格远端边界。"""
    if fitz is None or clip.width <= 1 or clip.height <= 1:
        return clip, False

    row_tolerance = max(2.0, (typical_line_h or 10.0) * 0.45)
    candidates: List[Tuple[Any, str, float]] = []
    for line_rect, font_size, text in text_lines:
        txt = text.strip()
        inter = line_rect & clip
        if not txt or inter.width <= 0 or inter.height <= 0:
            continue
        candidates.append((inter, txt, float(font_size or 0.0)))

    if not candidates:
        return clip, False

    candidates.sort(key=lambda item: (item[0].y0, item[0].x0))
    rows: List[List[Tuple[Any, str]]] = []
    row_font_sizes: List[List[float]] = []
    row_centers: List[float] = []
    for rect, txt, fs in candidates:
        center = (rect.y0 + rect.y1) / 2.0
        if rows and abs(center - row_centers[-1]) <= row_tolerance:
            rows[-1].append((rect, txt))
            if fs > 0:
                row_font_sizes[-1].append(fs)
            row_centers[-1] = sum((r.y0 + r.y1) / 2.0 for r, _ in rows[-1]) / len(rows[-1])
        else:
            rows.append([(rect, txt)])
            row_font_sizes.append([fs] if fs > 0 else [])
            row_centers.append(center)

    row_median_fs = [
        sorted(fs_list)[len(fs_list) // 2] if fs_list else 0.0
        for fs_list in row_font_sizes
    ]

    def _distinct_cells(row: List[Tuple[Any, str]]) -> List[Tuple[Any, str]]:
        distinct_cells: List[Tuple[Any, str]] = []
        for rect, text in sorted(row, key=lambda item: item[0].x0):
            if distinct_cells and rect.x0 <= distinct_cells[-1][0].x1 + 2.0:
                previous_rect, previous_text = distinct_cells[-1]
                distinct_cells[-1] = (previous_rect | rect, previous_text + " " + text)
            else:
                distinct_cells.append((rect, text))
        return distinct_cells

    row_distinct_cells = [_distinct_cells(row) for row in rows]

    def classify_table_row(row_idx: int) -> str:
        distinct_cells = row_distinct_cells[row_idx]
        if len(distinct_cells) > min_cells_per_row:
            return "strong"
        row_rect = distinct_cells[0][0]
        row_text = distinct_cells[0][1]
        for rect, _text in distinct_cells[1:]:
            row_rect = row_rect | rect
            row_text += " " + _text
        if len(distinct_cells) == min_cells_per_row:
            if row_rect.width >= clip.width * 0.55:
                return "strong"
            if row_rect.width >= clip.width * 0.20 and len(row_text) <= 160:
                return "weak"
            return "none"
        if len(distinct_cells) == 1:
            word_count = len(row_text.split())
            sentence_like = (
                len(row_text) > 100
                or word_count > 18
                or (len(row_text) > 70 and row_text.rstrip().endswith((".", "。", "!", "?", "；", ";")))
            )
            if (
                not sentence_like
                and clip.width * 0.12 <= row_rect.width <= clip.width * 0.92
            ):
                return "weak"
        return "none"

    row_kinds = [classify_table_row(idx) for idx in range(len(rows))]
    use_weak_rows = not any(kind == "strong" for kind in row_kinds)
    if direction == "above":
        ordered_indices = list(range(len(rows) - 1, -1, -1))
    else:
        ordered_indices = list(range(len(rows)))

    def summarize_row(idx: int) -> Tuple[Any, str]:
        row_rect = None
        row_text = ""
        for rect, text in sorted(rows[idx], key=lambda item: item[0].x0):
            row_rect = fitz.Rect(rect) if row_rect is None else row_rect | rect
            row_text += " " + text
        return row_rect, row_text.strip()

    row_summaries = [summarize_row(idx) for idx in range(len(rows))]
    max_bridge_gap = max(80.0, (typical_line_h or 10.0) * 7.0)

    def _selected_table_font_size() -> float:
        fs_vals = [row_median_fs[i] for i in selected if row_median_fs[i] > 0]
        if not fs_vals:
            return 0.0
        fs_vals.sort()
        return fs_vals[len(fs_vals) // 2]

    def _is_larger_font_prose_row(row_idx: int, table_fs: float) -> bool:
        """当前行字号显著大于已确认的紧凑表格字号，且呈正文尾行/行内标题首句形态。"""
        if table_fs <= 0 or row_median_fs[row_idx] < table_fs * 1.30:
            return False
        r_rect, r_text = row_summaries[row_idx]
        if r_rect is None:
            return False
        dcells = row_distinct_cells[row_idx]
        if len(dcells) == 1 and _is_wrapped_prose_tail(r_rect, r_text, text_lines, float(clip.width)):
            return True
        if _is_runin_prose_two_cell_row(dcells, r_text):
            return True
        if len(dcells) == 1 and len(r_text.split()) >= 10 and float(r_rect.width) >= float(clip.width) * 0.55:
            return True
        return False

    def has_future_table_evidence(position: int) -> bool:
        current_idx = ordered_indices[position]
        current_rect, _current_text = row_summaries[current_idx]
        if current_rect is None:
            return False
        table_fs = _selected_table_font_size()
        for future_position in range(position + 1, min(len(ordered_indices), position + 9)):
            future_idx = ordered_indices[future_position]
            future_rect, future_text = row_summaries[future_idx]
            if future_rect is None:
                continue
            if direction == "above":
                distance = current_rect.y0 - future_rect.y1
            else:
                distance = future_rect.y0 - current_rect.y1
            if distance > max_bridge_gap:
                break
            if _is_larger_font_prose_row(future_idx, table_fs):
                continue
            if (
                row_kinds[future_idx] == "strong"
                or (
                    row_kinds[future_idx] == "weak"
                    and bool(re.search(r"\d", future_text))
                    and future_rect.width <= clip.width * 0.70
                )
            ):
                return True
        return False

    selected: List[int] = []
    started = False
    sparse_rows = 0
    strong_rows = 0
    weak_rows = 0
    max_row_gap = max(18.0, (typical_line_h or 10.0) * 2.25)
    for position, idx in enumerate(ordered_indices):
        row_rect, row_text = row_summaries[idx]
        if started and selected:
            if _is_larger_font_prose_row(idx, _selected_table_font_size()):
                break
            previous_idx = selected[-1]
            if direction == "above":
                gap = min(r.y0 for r, _ in rows[previous_idx]) - max(r.y1 for r, _ in rows[idx])
            else:
                gap = min(r.y0 for r, _ in rows[idx]) - max(r.y1 for r, _ in rows[previous_idx])
            if gap > max_row_gap:
                word_count = len(row_text.split())
                numeric_count = len(re.findall(r"\d+(?:\.\d+)?%?", row_text))
                sentence_like = (
                    len(row_text) > 100
                    or word_count > 18
                    or (word_count >= 12 and numeric_count < 2)
                )
                bridges_strong_group = (
                    gap <= max_bridge_gap
                    and row_kinds[previous_idx] == "strong"
                    and row_kinds[idx] == "strong"
                    and not sentence_like
                )
                if not bridges_strong_group:
                    break

        is_numbered_section = bool(re.match(r"^\s*\d+(?:\.\d+)+\s+\S", row_text))
        has_numeric_evidence = bool(re.search(r"\d", row_text))
        weak_has_table_evidence = (
            row_kinds[idx] == "weak"
            and not is_numbered_section
            and (
                use_weak_rows
                or (
                    has_numeric_evidence
                    and row_rect is not None
                    and row_rect.width <= clip.width * 0.70
                )
                or has_future_table_evidence(position)
            )
        )
        if row_kinds[idx] == "strong" or weak_has_table_evidence:
            selected.append(idx)
            started = True
            sparse_rows = 0
            if row_kinds[idx] == "strong":
                strong_rows += 1
            else:
                weak_rows += 1
            continue
        if started:
            is_sparse_label = (
                row_rect is not None
                and row_rect.width < clip.width * 0.35
                and len(row_text) <= 30
                and not is_numbered_section
                and sparse_rows < 2
                and has_future_table_evidence(position)
            )
            if is_sparse_label:
                selected.append(idx)
                sparse_rows += 1
                continue
            break

    if len(selected) < 2 or (strong_rows == 0 and weak_rows < 3):
        return clip, False

    table_rect = None
    for idx in selected:
        for rect, _text in rows[idx]:
            table_rect = fitz.Rect(rect) if table_rect is None else table_rect | rect

    if table_rect is None:
        return clip, False

    new_clip = fitz.Rect(clip)
    if direction == "above":
        new_y0 = max(clip.y0, table_rect.y0 - pad)
        if new_y0 >= caption_rect.y0 or new_y0 <= clip.y0 + 0.5:
            return clip, False
        new_clip = fitz.Rect(clip.x0, new_y0, clip.x1, clip.y1)
    elif direction == "below":
        new_y1 = min(clip.y1, table_rect.y1 + pad)
        if new_y1 <= caption_rect.y1 or new_y1 >= clip.y1 - 0.5:
            return clip, False
        new_clip = fitz.Rect(clip.x0, clip.y0, clip.x1, new_y1)

    return new_clip, new_clip != clip

def _wraps_from_previous_line(
    line_rect: Any,
    text: str,
    text_lines: Optional[List[Tuple[Any, float, str]]],
    *,
    max_x_offset: float = 3.0,
    max_gap_ratio: float = 0.35,
) -> bool:
    """本行是否只是同栏上一行的折行续行，而不是独立单元格。

    折行续行与上一行左边界对齐、行距只剩字间空隙（远小于一个行高），
    且以小写字母接续。表格行之间至少留一个行高，据此与表内行区分。
    图题注常跨两行（"Fig. 2. ... from" / "source audio dataset."），
    末行又短又窄，只靠文本长度会把它当成单元格。
    """
    head = (text or "").lstrip()
    if not head or not head[0].islower():
        return False
    for prev, _size, _prev_text in text_lines or []:
        if prev is None or prev is line_rect:
            continue
        if prev.y1 > line_rect.y0:
            continue
        if abs(prev.x0 - line_rect.x0) > max_x_offset:
            continue
        if line_rect.y0 - prev.y1 <= max_gap_ratio * max(1.0, line_rect.height):
            return True
    return False


def _other_side_line_continues_table(
    line_rect: Any,
    text: str,
    text_lines: Optional[List[Tuple[Any, float, str]]],
    mid: float,
    side: str,
    caption_rect: Any,
    clip: Any,
    max_cell_text_len: int = 40,
) -> bool:
    """判断另一侧的短文字行是否为通栏表格的延续单元格。

    无边框通栏表的右侧单元格与表内行 y 居中对齐（同一行跨栏延续），
    旧实现只数行数，会把它们当右栏正文触发收窄，把右半表切掉。
    判据：该行不是完整正文句，且与题注侧某条表内行有
    显著垂直重叠。PDF 字形框的 y 坐标常有几点偏移，不再使用固定
    3.5pt 中心距离。双栏正文即使基线对齐，也先由句子形态排除。
    """
    txt = (text or "").strip()
    words = re.findall(r"[A-Za-z]+(?:['’-][A-Za-z]+)?", txt)
    has_numeric_cell = bool(re.search(r"\d", txt)) and len(words) <= 4
    has_prose_verb = bool(re.search(
        r"\b(?:am|is|are|was|were|be|been|has|have|had|do|does|did|can|could|"
        r"will|would|may|might|shows?|uses?|covers?|includes?|contains?|provides?|"
        r"achieves?|outperforms?|discuss(?:es|ed)?|evaluat(?:es|ed))\b",
        txt,
        re.IGNORECASE,
    ))
    sentence_like = (
        len(txt) > 80
        or len(words) > 16
        or (
            not has_numeric_cell
            and len(words) >= 5
            and (
                has_prose_verb
                or txt.rstrip().endswith((".", "。", "!", "?", "；", ";"))
            )
        )
    )
    if sentence_like:
        return False
    # 单元格文本短。整栏宽的长句即使不带谓语也是相邻栏的正文或题注，
    # 例如 "Fig. 2. Pipeline for generating an arbitration scenario from"
    # ——它恰好与右栏表格某行同高，会被误判成跨栏延续单元格，让右栏表格
    # 永远确认不了栏界。
    if len(txt) > max_cell_text_len and line_rect.width >= 0.35 * max(1.0, clip.width):
        return False
    if _wraps_from_previous_line(line_rect, txt, text_lines):
        return False
    for partner, _fs, partner_text in text_lines or []:
        if partner is None or partner is line_rect:
            continue
        if not (partner_text or "").strip():
            continue
        if side == "left":
            # 另一侧在右栏：伙伴必须在题注侧（左半）
            if partner.x0 > mid - 8:
                continue
        else:
            if partner.x1 < mid + 8:
                continue
        # 伙伴须与表框纵向相交（即表内行），且不能是题注自身
        if min(partner.y1, clip.y1) - max(partner.y0, clip.y0) <= 0:
            continue
        if (partner & caption_rect).get_area() > 0:
            continue
        overlap = min(partner.y1, line_rect.y1) - max(partner.y0, line_rect.y0)
        min_height = min(max(0.0, partner.height), max(0.0, line_rect.height))
        if min_height > 0 and overlap / min_height >= 0.30:
            return True
    return False


def _detect_column_boundary(
    text_lines: Optional[List[Tuple[Any, float, str]]],
    clip: Any,
    page_rect: Any,
    *,
    min_gap: float = 6.0,
    max_offset_ratio: float = 0.15,
) -> Optional[float]:
    """从行框的 x 投影估计栏界，比页中线更贴近真实的栏间空白。

    窄栏排版里页中线可能落在栏内：PARADISE 第 9 页页中线 306 落在右栏
    (301.7..523.7) 内，按页中线 ±8 判「另一栏」会把右栏正文整片漏掉，
    于是误判成通栏表、表框横贯两栏。这里取裁剪带内相邻行段之间、最靠
    页中线的空白间隙中心；偏移超过页面宽度 max_offset_ratio 的间隙不
    采信（宁可用页中线，也不把页边距之类的空白当栏界）。
    """
    if clip is None or page_rect is None or page_rect.width <= 1:
        return None
    spans: List[Tuple[float, float]] = []
    for rect, _fs, text in text_lines or []:
        if rect is None or not str(text).strip():
            continue
        if min(rect.y1, clip.y1) - max(rect.y0, clip.y0) < 4:
            continue
        if rect.x1 - rect.x0 <= 0:
            continue
        spans.append((rect.x0, rect.x1))
    if len(spans) < 2:
        return None
    spans.sort()
    merged: List[List[float]] = []
    for x0, x1 in spans:
        if merged and x0 <= merged[-1][1] + 1.0:
            merged[-1][1] = max(merged[-1][1], x1)
        else:
            merged.append([x0, x1])
    page_mid = (page_rect.x0 + page_rect.x1) / 2.0
    best_gap = 0.0
    best_center: Optional[float] = None
    for (_a0, a1), (b0, _b1) in zip(merged, merged[1:]):
        gap = b0 - a1
        if gap < min_gap:
            continue
        center = (a1 + b0) / 2.0
        if abs(center - page_mid) > page_rect.width * max_offset_ratio:
            continue
        if best_center is None or gap > best_gap:
            best_gap, best_center = gap, center
    return best_center


def table_spans_both_columns(
    clip: Any,
    caption_rect: Any,
    page_rect: Any,
    text_lines: Optional[List[Tuple[Any, float, str]]] = None,
    *,
    min_cells: int = 2,
) -> bool:
    """题注侧的表是否跨过栏界（另一栏只是本表延续的单元格）。

    通栏表在另一栏的行与题注侧表内行同行对齐（见
    _other_side_line_continues_table）。此时"题注窄 ⇒ 内容与题注同栏"
    的通用启发式会把半张表当成邻栏正文切掉，必须让位。
    """
    if fitz is None or clip is None or page_rect is None or page_rect.width <= 1:
        return False
    if clip.width < page_rect.width * 0.75:
        return False
    mid = (page_rect.x0 + page_rect.x1) / 2.0
    cap_cx = (caption_rect.x0 + caption_rect.x1) / 2.0
    if abs(cap_cx - mid) < page_rect.width * 0.08:
        return False
    side = "left" if cap_cx < mid else "right"
    boundary = _detect_column_boundary(text_lines, clip, page_rect)
    if boundary is None:
        boundary = mid
    cells = 0
    for line_rect, _fs, text in text_lines or []:
        if line_rect is None:
            continue
        if min(line_rect.y1, clip.y1) - max(line_rect.y0, clip.y0) < 4:
            continue
        if side == "left":
            if line_rect.x0 <= boundary - 8:
                continue
        elif line_rect.x1 >= boundary + 8:
            continue
        if _other_side_line_continues_table(
            line_rect, text, text_lines, boundary, side, caption_rect, clip,
        ):
            cells += 1
    return cells >= min_cells


def limit_table_clip_to_caption_column(
    clip: Any,
    caption_rect: Any,
    page_rect: Any,
    text_lines: Optional[List[Tuple[Any, float, str]]] = None,
    drawings: Optional[List] = None,
) -> Any:
    """双栏页里，单栏题注的表框不要横贯另一栏。

    通栏横线仍然保留整页宽度。另一栏没有独立文字时也不收窄，
    避免把单栏论文里左对齐的通栏表裁掉。另一栏的文字行须先确认
    不是通栏表的跨栏延续行（见 _other_side_line_continues_table）
    才计入收窄证据。分栏判断得到的范围是后续宽度恢复的上限。
    """
    if fitz is None or clip is None or page_rect is None or page_rect.width <= 1:
        return clip
    if clip.width < page_rect.width * 0.75:
        return clip
    mid = (page_rect.x0 + page_rect.x1) / 2.0
    cap_cx = (caption_rect.x0 + caption_rect.x1) / 2.0
    if abs(cap_cx - mid) < page_rect.width * 0.08:
        return clip
    side = "left" if cap_cx < mid else "right"
    # 栏界取实测的栏间空白（见 _detect_column_boundary）：页中线只是回退。
    boundary = _detect_column_boundary(text_lines, clip, page_rect)
    if boundary is None:
        boundary = mid
    rules = []
    for drawing in drawings or []:
        raw = drawing.get("rect") if isinstance(drawing, dict) else None
        if raw is None:
            continue
        rect = fitz.Rect(raw)
        if rect.height > 2.5 or rect.width <= 0:
            continue
        if rect.y1 < clip.y0 or rect.y0 > clip.y1:
            continue
        rules.append(rect)
    # Word 等导出的横线可按单元格拆成多个 drawing；只连接同高且
    # 间隙极小的线段，不跨越双栏之间的留白。
    merged_rules = []
    for rect in sorted(rules, key=lambda r: (r.y0, r.x0)):
        for i, merged in enumerate(merged_rules):
            if (abs((rect.y0 + rect.y1 - merged.y0 - merged.y1) / 2) <= 1.0
                    and rect.x0 <= merged.x1 + 2.0 and rect.x1 >= merged.x0 - 2.0):
                merged_rules[i] = merged | rect
                break
        else:
            merged_rules.append(rect)
    for rect in merged_rules:
        if rect.width >= page_rect.width * 0.65:
            return clip
    other = 0
    continuation_cells = 0
    for line_rect, _fs, text in text_lines or []:
        if line_rect is None:
            continue
        if min(line_rect.y1, clip.y1) - max(line_rect.y0, clip.y0) < 4:
            continue
        if side == "left" and line_rect.x0 > boundary - 8:
            pass
        elif side == "right" and line_rect.x1 < boundary + 8:
            pass
        else:
            continue
        if _other_side_line_continues_table(
            line_rect, text, text_lines, boundary, side, caption_rect, clip,
        ):
            continuation_cells += 1
            continue
        other += 1
    # Repeated column-local rules also establish a column when the other
    # column contains a figure rather than body text.
    local_rules = [
        rect for rect in merged_rules
        if rect.width >= caption_rect.width * 0.65
        and ((side == "left" and rect.x1 < boundary)
             or (side == "right" and rect.x0 > boundary))
    ]
    crosses_gutter = any(rect.x0 < boundary - 8 and rect.x1 > boundary + 8
                         for rect in merged_rules)
    # 跨栏延续单元格是通栏表自身的证据：此时的左右分组横线只是同一张表
    # 的列组边框，不是邻栏表格的栏界，不得据此收窄把右半表切掉。
    ruled_column = (
        len(local_rules) >= 2
        and not crosses_gutter
        and continuation_cells == 0
    )
    if other < 2 and not ruled_column:
        return clip
    gutter = 8.0
    if side == "left":
        narrowed = fitz.Rect(clip.x0, clip.y0, min(clip.x1, boundary - gutter), clip.y1)
    else:
        narrowed = fitz.Rect(max(clip.x0, boundary + gutter), clip.y0, clip.x1, clip.y1)
    return narrowed


def restore_table_clip_width(
    clip: Any,
    base_clip: Any,
    *,
    table_band_changed: bool,
    min_width_ratio: float = 0.40,
    pre_narrow_clip: Any = None,
    text_lines: Optional[List[Tuple[Any, float, str]]] = None,
    max_cell_text_len: int = 40,
) -> Any:
    """可靠表格行带成立时，恢复被对象裁切误缩成局部列的 X 范围。

    恢复不得越过 base_clip 已确认的栏位或相邻题注边界。
    pre_narrow_clip 仅保留旧调用兼容；它也必须受 base_clip 约束。
    text_lines 提供时按「框外仍有单元格文本」判断，只认 max_cell_text_len
    以内的短文本；未提供时退回 min_width_ratio 比例阈值。
    """
    if fitz is None or not table_band_changed or base_clip.width <= 1:
        return clip
    original = pre_narrow_clip
    if original is None or original.width <= 1:
        original = base_clip
    original = fitz.Rect(max(original.x0, base_clip.x0), clip.y0,
                         min(original.x1, base_clip.x1), clip.y1)
    if original.width <= 1:
        return clip
    if text_lines is not None:
        # 只有「短单元格文本」才算被误裁的表格内容。整行宽的长句是相邻栏
        # 的正文段落或图题注：把它们当作丢失的单元格，等于把邻栏吞进表格
        # 截图（Alexa Table 1 曾因此从右栏扩到整页宽）。
        lost_cells = [rect for rect, _size, text in text_lines
                      if text.strip() and len(text.strip()) <= max_cell_text_len
                      and rect.height > 0
                      and (rect & original).height >= 0.5 * rect.height
                      and (rect & original).width > 0
                      and (rect.x0 < clip.x0 - 1 or rect.x1 > clip.x1 + 1)]
        if not lost_cells:
            return clip
        return fitz.Rect(
            max(original.x0, min(clip.x0, min(r.x0 for r in lost_cells) - 4)),
            clip.y0,
            min(original.x1, max(clip.x1, max(r.x1 for r in lost_cells) + 4)),
            clip.y1,
        )
    if clip.width >= original.width * min_width_ratio:
        return clip
    return fitz.Rect(original.x0, clip.y0, original.x1, clip.y1)


def top_edge_cuts_body_line(
    clip: Any,
    text_lines: List[Tuple[Any, float, str]],
    *,
    min_width_ratio: float = 0.5,
) -> bool:
    """裁剪框上边缘是否正好切在一条较宽的正文行中间。

    这种上边缘本身就是「正文行被切了一半」的状态：遮掉文字后 autocrop
    再也没有这条行的墨迹作左右边界，只能退到表格横线内缘（Gemini 表 12
    左边界 57.7→69）。此时不遮文字，让 autocrop 按实际墨迹取边，再由
    后续 y 方向收边把行裁掉。
    """
    if fitz is None or clip.width <= 1:
        return False
    for rect, _size, text in text_lines or []:
        if rect.height <= 0 or not str(text).strip():
            continue
        if float(rect.y0) >= float(clip.y0) - 0.5:
            continue
        if float(rect.y1) <= float(clip.y0) + 0.5:
            continue
        inter = rect & clip
        if inter.width <= 0:
            continue
        if float(inter.width) / float(clip.width) >= min_width_ratio:
            return True
    return False


def tighten_table_right_after_cut_row(
    clip: Any,
    pre_trim_clip: Any,
    text_lines: List[Tuple[Any, float, str]],
    object_rects: List[Any],
    *,
    pad: float = 4.8,
    scale: Optional[float] = None,
    pad_px: Optional[int] = None,
) -> Any:
    """远端 y 收边切断正文行后，把被该行带宽的右边界收回表格内容。

    方向为 above 时，表格上方的正文行可能跨在中间裁剪框的上边缘：pixmap
    自动裁切会把它露出的几行墨迹算进内容宽度，右边界因此比表格本身宽出
    十几到几十点；随后 y 方向把该行裁掉，x 方向的余量却留了下来（Gemini
    表 12：y0 511.8 处的正文行把 x1 从 526.4 撑到 537.8）。这里只在
    「上边缘确实切断了一行、且该行伸进右侧多余区域」时，按最终 y 范围内
    完整内容的右缘加 pad 收回；正常表格的右边界已是内容 + pad，不受影响。

    给了 ``scale``（每 pt 像素数）与 ``pad_px`` 时，右缘对齐渲染像素栅格：
    内容最后一列像素 + pad 像素再加半像素。否则内容右缘落在一列像素中间
    时，pixmap 的整点取整会把这一列切掉——同一内容得到少一像素的截图
    （Gemini 表 12 因此与旧基准差 1px / 13B）。
    """
    if fitz is None or clip.width <= 1 or clip.height <= 1 or pre_trim_clip is None:
        return clip
    cut_rows = [
        rect for rect, _size, _text in (text_lines or [])
        if rect.height > 0
        and float(rect.y0) < float(pre_trim_clip.y0) - 0.5
        and float(rect.y1) > float(pre_trim_clip.y0) + 0.5
    ]
    if not cut_rows:
        return clip
    content_x1 = None
    for rect in list(object_rects or []) + [line for line, _s, _t in (text_lines or [])]:
        if rect.width <= 0:
            continue
        # 只算完整落在最终 y 范围内的内容；跨在最终上边缘的行正是污染源。
        if float(rect.y0) < float(clip.y0) - 0.5:
            continue
        if float(rect.y1) <= float(clip.y0) + 0.5 or float(rect.y0) >= float(clip.y1) - 0.5:
            continue
        content_x1 = rect.x1 if content_x1 is None else max(content_x1, float(rect.x1))
    if content_x1 is None:
        return clip
    if scale and scale > 0 and pad_px is not None:
        limit = (math.ceil(content_x1 * scale) + int(pad_px) + 0.5) / scale
    else:
        limit = content_x1 + pad
    limit = min(float(clip.x1), limit)
    if limit >= float(clip.x1) - 1.0:
        return clip
    if max(float(rect.x1) for rect in cut_rows) <= limit + 1.0:
        return clip
    return fitz.Rect(clip.x0, clip.y0, limit, clip.y1)


def restore_table_tail_after_layout_trim(
    original_clip: Any,
    adjusted_clip: Any,
    text_lines: List[Tuple[Any, float, str]],
    direction: str,
    *,
    min_tail_height: float = 12.0,
) -> Any:
    """当 layout 远端裁剪误切掉表格尾部行时，恢复表格尾部边界。"""
    if fitz is None or original_clip.width <= 1 or original_clip.height <= 1:
        return adjusted_clip
    if adjusted_clip.width <= 1 or adjusted_clip.height <= 1:
        return adjusted_clip

    if direction == "below":
        if adjusted_clip.y1 >= original_clip.y1 - min_tail_height:
            return adjusted_clip
        tail_clip = fitz.Rect(
            adjusted_clip.x0,
            adjusted_clip.y1,
            adjusted_clip.x1,
            original_clip.y1,
        )
        if looks_like_table_text(tail_clip, text_lines):
            return fitz.Rect(
                adjusted_clip.x0,
                adjusted_clip.y0,
                adjusted_clip.x1,
                original_clip.y1,
            )
    elif direction == "above":
        if adjusted_clip.y0 <= original_clip.y0 + min_tail_height:
            return adjusted_clip
        tail_clip = fitz.Rect(
            adjusted_clip.x0,
            original_clip.y0,
            adjusted_clip.x1,
            adjusted_clip.y0,
        )
        if looks_like_table_text(tail_clip, text_lines):
            return fitz.Rect(
                adjusted_clip.x0,
                original_clip.y0,
                adjusted_clip.x1,
                adjusted_clip.y1,
            )

    return adjusted_clip

def _is_short_table_header_label(text: str) -> bool:
    txt = (text or "").strip()
    if not txt:
        return False
    words = txt.split()
    return (
        len(txt) <= 40
        and len(words) <= 4
        and not txt.rstrip().endswith((".", "。", "!", "?", "；", ";"))
    )


def _caption_overlap_blocks_header(line_rect: Any, caption_rect: Any, text: str) -> bool:
    """Skip caption-overlapping lines, but keep short header cells that only graze the caption."""
    overlap = line_rect & caption_rect
    if overlap.width <= 0 or overlap.height <= 0:
        return False
    if _is_short_table_header_label(text) and overlap.height < max(4.0, line_rect.height * 0.5):
        return False
    return True


def expand_clip_to_nearby_table_header(
    original_clip: Any,
    limited_clip: Any,
    text_lines: List[Tuple[Any, float, str]],
    caption_rect: Any,
    direction: str,
    *,
    pad: float = 4.0,
    max_gap: float = 8.0,
    max_header_height: float = 60.0,
    table_probe_height: float = 180.0,
) -> Any:
    """恢复被 layout blocker 裁掉的多行表头。"""
    if fitz is None or not text_lines:
        return limited_clip
    if original_clip.width <= 1 or original_clip.height <= 1:
        return limited_clip
    if limited_clip.width <= 1 or limited_clip.height <= 1:
        return limited_clip

    def _collect_header_candidates(
        clip: Any,
        band: Any,
        toward_caption: str,
        search_clip: Any,
    ) -> List[Any]:
        # 估算当前表体字号：用于识别显著更大字号的正文段落，避免误当表头
        inner_fs = sorted(
            float(fs)
            for r, fs, t in text_lines
            if r is not None and (t or "").strip() and float(fs or 0.0) > 0
            and (r & clip).height >= max(2.0, float(r.height) * 0.5)
            and (r & clip).width > 0
        )
        table_med_fs = inner_fs[len(inner_fs) // 2] if inner_fs else 0.0
        found: List[Any] = []
        for line_rect, font_size, text in text_lines:
            txt = (text or "").strip()
            if not txt:
                continue
            if re.match(r"^\s*(?:Figure|Table)\s+\S+", txt, re.I):
                continue
            if _caption_overlap_blocks_header(line_rect, caption_rect, txt):
                continue
            if len(txt) > 140:
                continue
            if len(txt) > 80 and txt.rstrip().endswith((".", "。", "!", "?", "；", ";")):
                continue
            words = txt.split()
            larger_prose_font = table_med_fs > 0 and float(font_size or 0.0) >= table_med_fs * 1.30
            if larger_prose_font and (
                (len(words) >= 8 and float(line_rect.width) >= float(search_clip.width) * 0.55)
                or (len(words) >= 6 and txt.rstrip().endswith("-"))
                or _is_wrapped_prose_tail(line_rect, txt, text_lines, float(search_clip.width))
            ):
                continue

            inter = line_rect & band
            if inter.width <= 0 or inter.height <= 0:
                continue
            if inter.width < max(24.0, search_clip.width * 0.04):
                continue

            if toward_caption in ("above", "below_near"):
                if line_rect.y0 >= clip.y0:
                    continue
                if line_rect.y0 < clip.y0 - max_header_height:
                    continue
                found.append(line_rect)
            elif toward_caption == "below_far" and line_rect.y1 > clip.y1:
                found.append(line_rect)
        return found

    def _apply_near_header(clip: Any, band_y0: float, band_y1: float, y0_floor: float) -> Any:
        probe = fitz.Rect(
            clip.x0,
            clip.y0,
            clip.x1,
            min(clip.y1, clip.y0 + table_probe_height),
        )
        if not looks_like_table_text(probe, text_lines, min_lines=3):
            return clip
        band = fitz.Rect(original_clip.x0, band_y0, original_clip.x1, band_y1)
        candidates = _collect_header_candidates(clip, band, "below_near" if direction == "below" else "above", original_clip)
        if len(candidates) < 2:
            return clip
        nearest_gap = clip.y0 - max(r.y1 for r in candidates)
        if nearest_gap > max_gap:
            return clip
        new_y0 = max(y0_floor, min(r.y0 for r in candidates) - pad)
        if new_y0 < clip.y0 and clip.y1 - new_y0 >= 40.0:
            return fitz.Rect(clip.x0, new_y0, clip.x1, clip.y1)
        return clip

    if direction == "above":
        if limited_clip.y0 <= original_clip.y0 + 0.5:
            return limited_clip
        return _apply_near_header(
            limited_clip,
            max(original_clip.y0, limited_clip.y0 - max_header_height),
            limited_clip.y0 + max_gap,
            original_clip.y0,
        )

    if direction != "below":
        return limited_clip

    recovered = limited_clip
    probe = fitz.Rect(
        recovered.x0,
        recovered.y0,
        recovered.x1,
        min(recovered.y1, recovered.y0 + table_probe_height),
    )
    if looks_like_table_text(probe, text_lines, min_lines=3):
        title_floor = caption_rect.y0 + min(12.0, max(8.0, caption_rect.height * 0.15))
        recovered = _apply_near_header(
            recovered,
            recovered.y0 - max_header_height,
            recovered.y0 + max_gap,
            title_floor,
        )

    far_side_cut = limited_clip.y1 < original_clip.y1 - 0.5
    if not far_side_cut:
        return recovered

    far_probe = fitz.Rect(
        recovered.x0,
        max(recovered.y0, recovered.y1 - table_probe_height),
        recovered.x1,
        recovered.y1,
    )
    if not looks_like_table_text(far_probe, text_lines, min_lines=3):
        return recovered
    band = fitz.Rect(
        original_clip.x0,
        recovered.y1 - max_gap,
        original_clip.x1,
        min(original_clip.y1, recovered.y1 + max_header_height),
    )
    candidates = _collect_header_candidates(recovered, band, "below_far", original_clip)
    if len(candidates) < 2:
        return recovered
    nearest_gap = min(r.y0 for r in candidates) - recovered.y1
    if nearest_gap > max_gap:
        return recovered
    new_y1 = min(original_clip.y1, max(r.y1 for r in candidates) + pad)
    if new_y1 > recovered.y1 and new_y1 - recovered.y0 >= 40.0:
        return fitz.Rect(recovered.x0, recovered.y0, recovered.x1, new_y1)
    return recovered

def expand_table_clip_to_text_bounds(
    clip: Any,
    reference_clip: Any,
    caption_rect: Any,
    text_lines: List[Tuple[Any, float, str]],
    direction: str,
    layout_text_blocks: Optional[List[Any]] = None,
    *,
    pad: float = 2.5,
    max_expand: float = 8.0,
    far_max_expand: float = 160.0,
    connected_row_gap: float = 24.0,
    min_caption_gap: float = 1.0,
) -> Any:
    """给 Table final 增加少量文本 bbox 安全边距，避免 autocrop 贴字。"""
    if fitz is None or clip.width <= 1 or clip.height <= 1:
        return clip
    if reference_clip.width <= 1 or reference_clip.height <= 1:
        return clip
    table_like_before_trim = looks_like_table_text(clip, text_lines)

    def _is_caption_like(txt: str) -> bool:
        return bool(re.match(r"^\s*(?:Table|Figure|Tab\.?|Fig\.?)\s+\S+", txt, re.I))

    def _group_rows(search_rect: Any) -> List[Tuple[Any, int, str]]:
        rows: List[List[Tuple[Any, str]]] = []
        centers: List[float] = []
        for line_rect, _font_size, text in sorted(
            text_lines,
            key=lambda item: (item[0].y0, item[0].x0),
        ):
            txt = (text or "").strip()
            if not txt or _is_caption_like(txt):
                continue
            if (line_rect & caption_rect).width > 0 and (line_rect & caption_rect).height > 0:
                continue
            inter = line_rect & search_rect
            if inter.width <= 0 or inter.height <= 0:
                continue
            if inter.width < max(10.0, clip.width * 0.02):
                continue
            center = (line_rect.y0 + line_rect.y1) / 2.0
            if rows and abs(center - centers[-1]) <= 3.5:
                rows[-1].append((line_rect & search_rect, txt))
                centers[-1] = sum((r.y0 + r.y1) / 2.0 for r, _txt in rows[-1]) / len(rows[-1])
            else:
                rows.append([(line_rect & search_rect, txt)])
                centers.append(center)

        row_rects: List[Tuple[Any, int, str]] = []
        for row in rows:
            row_rect = fitz.Rect(row[0][0])
            parts: List[str] = []
            for rect, txt in row:
                row_rect |= rect
                parts.append(txt)
            row_rects.append((row_rect, len(row), " ".join(parts).strip()))
        return row_rects

    def _looks_like_table_row(row_rect: Any, part_count: int, text: str) -> bool:
        words = text.split()
        numeric_count = len(re.findall(r"\d+(?:\.\d+)?%?|[-–]|/", text))
        if part_count >= 2:
            return True
        if numeric_count >= 2 and row_rect.width <= clip.width * 0.90:
            return True
        if len(text) <= 45:
            return True
        if row_rect.width <= clip.width * 0.55 and len(words) <= 14:
            return True
        return False

    def _looks_like_structured_table_row(row_rect: Any, part_count: int, text: str) -> bool:
        return part_count >= 2

    inner_clip_fs = sorted(
        float(fs)
        for r, fs, t in text_lines
        if r is not None and (t or "").strip() and float(fs or 0.0) > 0
        and (r & clip).height >= max(2.0, float(r.height) * 0.5)
        and (r & clip).width > 0
    )
    clip_table_med_fs = inner_clip_fs[len(inner_clip_fs) // 2] if inner_clip_fs else 0.0

    def _row_max_font_size(row_rect: Any) -> float:
        best = 0.0
        for r, fs, t in text_lines:
            if r is None or not (t or "").strip():
                continue
            if min(r.y1, row_rect.y1) - max(r.y0, row_rect.y0) >= max(2.0, float(r.height) * 0.5):
                if min(r.x1, row_rect.x1) - max(r.x0, row_rect.x0) > 0:
                    best = max(best, float(fs or 0.0))
        return best

    def _looks_like_body_row(row_rect: Any, part_count: int, text: str) -> bool:
        # 章节/附录编号与标题常被 PDF 拆成 1～2 个同高片段。字号明显大于已确认
        # 表格时应停止扩边，不能只因同一行存在两个片段就继续加行。
        if part_count <= 2 and re.match(
            r"^(?:[A-Z]\.\d+(?:\.\d+)*\.?\s+\S|\d+(?:\.\d+)+\.?\s+[A-Za-z\u4e00-\u9fff]|\d+\.?\s+[A-Z][A-Za-z]{2,}|(?:Appendix\s+)?[A-Z]\.?\s+[A-Z][A-Za-z]{2,})",
            text.strip(),
        ):
            if clip_table_med_fs > 0 and _row_max_font_size(row_rect) >= clip_table_med_fs * 1.30:
                return True
        if part_count >= 2:
            return False
        if (
            clip_table_med_fs > 0
            and _row_max_font_size(row_rect) >= clip_table_med_fs * 1.30
            and _is_wrapped_prose_tail(row_rect, text, text_lines, float(reference_clip.width))
        ):
            return True
        words = text.split()
        stripped = text.strip()
        sentence_like = (
            len(stripped) > 80
            or len(words) > 16
            or (len(stripped) > 50 and stripped.rstrip().endswith((".", "。", "!", "?", "；", ";")))
        )
        if sentence_like and row_rect.width >= clip.width * 0.55:
            return True
        if len(words) < 8:
            return False
        if row_rect.width < clip.width * 0.60:
            return False
        return True

    def _looks_like_body_line(line_rect: Any, text: str) -> bool:
        words = text.split()
        if len(words) < 8:
            return False
        if line_rect.width < clip.width * 0.60:
            return False
        return True

    def _numeric_token_count(text: str) -> int:
        return len(re.findall(r"\d+(?:\.\d+)?%?|[-–]|/", text))

    def _block_text(block: Any) -> str:
        units = getattr(block, "units", None) or []
        if units:
            return " ".join((getattr(unit, "text", "") or "").strip() for unit in units).strip()
        return ""

    def _expand_far_side_to_layout_row(current: Any) -> Any:
        if not layout_text_blocks:
            return current
        blocks: List[Tuple[Any, str, str]] = []
        for block in layout_text_blocks:
            rect = getattr(block, "bbox", None)
            block_type = getattr(block, "block_type", "") or ""
            if rect is None:
                continue
            text = _block_text(block)
            if not text:
                continue
            blocks.append((rect, block_type, text))
        if not blocks:
            return current

        def _same_row_peer_rects(title_rect: Any) -> List[Any]:
            peers: List[Any] = []
            for rect, block_type, text in blocks:
                if rect is title_rect:
                    continue
                overlap = min(rect.y1, title_rect.y1) - max(rect.y0, title_rect.y0)
                if overlap <= 0.45 * min(rect.height, title_rect.height):
                    continue
                if rect.x1 > title_rect.x0 + 1 and rect.x0 < title_rect.x1 - 1:
                    continue
                if re.match(r"^\s*\d+(?:\.\d+)*$", text):
                    continue
                if rect.width >= 0.55 * current.width and len(text.split()) >= 8:
                    continue
                if block_type in ("paragraph_group", "list_group") or block_type.startswith("title_"):
                    peers.append(rect)
            return peers

        candidates: List[Any] = []
        for rect, block_type, text in blocks:
            if not block_type.startswith("title_"):
                continue
            if direction == "below":
                gap_to_edge = rect.y0 - current.y1
                if not (0 <= gap_to_edge <= connected_row_gap):
                    continue
            elif direction == "above":
                gap_to_edge = current.y0 - rect.y1
                if not (0 <= gap_to_edge <= connected_row_gap):
                    continue
            else:
                continue
            peers = _same_row_peer_rects(rect)
            if not peers:
                continue
            row_rect = fitz.Rect(rect)
            for peer in peers:
                row_rect |= peer
            candidates.append(row_rect)

        if not candidates:
            return current
        if direction == "below":
            new_y1 = min(reference_clip.y1, max(row.y1 for row in candidates) + pad)
            if new_y1 > current.y1 + 0.5 and new_y1 - current.y0 >= 40.0:
                return fitz.Rect(current.x0, current.y0, current.x1, new_y1)
        elif direction == "above":
            new_y0 = max(reference_clip.y0, min(row.y0 for row in candidates) - pad)
            if new_y0 < current.y0 - 0.5 and current.y1 - new_y0 >= 40.0:
                return fitz.Rect(current.x0, new_y0, current.x1, current.y1)
        return current

    def _trim_far_side_body_prefix(current: Any) -> Any:
        rows = _group_rows(current)
        if not rows:
            return current

        if direction == "above":
            ordered = sorted(rows, key=lambda item: item[0].y0)
            body_seen = False
            for row, part_count, text in ordered:
                if row.y1 <= current.y0 + 0.5:
                    continue
                if _looks_like_body_row(row, part_count, text):
                    body_seen = True
                    continue
                if body_seen and _looks_like_structured_table_row(row, part_count, text):
                    new_y0 = max(current.y0, row.y0 - pad)
                    if new_y0 > current.y0 + 0.5 and current.y1 - new_y0 >= 40.0:
                        return fitz.Rect(current.x0, new_y0, current.x1, current.y1)
                    return current
                if not body_seen and _looks_like_table_row(row, part_count, text):
                    return current
        elif direction == "below":
            ordered = sorted(rows, key=lambda item: item[0].y0, reverse=True)
            body_seen = False
            for row, part_count, text in ordered:
                if row.y0 >= current.y1 - 0.5:
                    continue
                if _looks_like_body_row(row, part_count, text):
                    body_seen = True
                    continue
                if body_seen and _looks_like_structured_table_row(row, part_count, text):
                    new_y1 = min(current.y1, row.y1 + pad)
                    if new_y1 < current.y1 - 0.5 and new_y1 - current.y0 >= 40.0:
                        return fitz.Rect(current.x0, current.y0, current.x1, new_y1)
                    return current
                if not body_seen and _looks_like_table_row(row, part_count, text):
                    return current
        return current

    def _trim_far_side_to_first_structured_row(current: Any) -> Any:
        """裁掉 Table final 远端被带入的正文尾句或大段空白。

        只在能看到强结构表格行时触发；单个短文本行不作为安全起点，避免把
        普通正文尾句误当表格。
        """
        rows = _group_rows(current)
        if not rows:
            return current

        def _looks_like_noise_prefix_row(row_rect: Any, part_count: int, text: str) -> bool:
            if part_count >= 2:
                return False
            stripped = text.strip()
            if not stripped:
                return True
            if _looks_like_body_row(row_rect, part_count, stripped):
                return True
            if stripped.endswith((".", "。", "!", "?", "；", ";")):
                return True
            return False

        if direction == "above":
            ordered = sorted(rows, key=lambda item: item[0].y0)
            for row, part_count, text in ordered:
                if row.y0 < current.y0 - 0.5:
                    continue
                strong_table_start = part_count >= 2
                if not strong_table_start:
                    continue
                leading_rows = [
                    prior
                    for prior in ordered
                    if prior[0].y1 <= row.y0 + 0.5 and prior[0].y0 >= current.y0 - 0.5
                ]
                has_leading_noise = bool(leading_rows)
                large_gap = row.y0 - current.y0 > max(18.0, 1.5 * typical_line_height_from_rows(rows))
                if has_leading_noise:
                    nearby_header = any(
                        not _looks_like_noise_prefix_row(prior_row, prior_parts, prior_text)
                        and row.y0 - prior_row.y1 <= connected_row_gap
                        for prior_row, prior_parts, prior_text in leading_rows
                    )
                    if nearby_header:
                        return current
                if has_leading_noise or large_gap:
                    new_y0 = max(current.y0, row.y0 - pad)
                    if new_y0 > current.y0 + 0.5 and current.y1 - new_y0 >= 40.0:
                        return fitz.Rect(current.x0, new_y0, current.x1, current.y1)
                return current

        elif direction == "below":
            ordered = sorted(rows, key=lambda item: item[0].y0, reverse=True)
            for row, part_count, text in ordered:
                if row.y1 > current.y1 + 0.5:
                    continue
                strong_table_end = part_count >= 2
                if not strong_table_end:
                    continue
                trailing_rows = [
                    later
                    for later in ordered
                    if later[0].y0 >= row.y1 - 0.5 and later[0].y1 <= current.y1 + 0.5
                ]
                has_trailing_noise = bool(trailing_rows)
                large_gap = current.y1 - row.y1 > max(18.0, 1.5 * typical_line_height_from_rows(rows))
                if has_trailing_noise:
                    nearby_footer = any(
                        (
                            not _looks_like_noise_prefix_row(later_row, later_parts, later_text)
                            or (
                                later_parts == 1
                                and later_row.width <= current.width * 0.45
                                and len(later_text.split()) <= 8
                                and not re.match(r"^\s*\d+(?:\.\d+)+\s+\S", later_text)
                            )
                        )
                        and later_row.y0 - row.y1 <= connected_row_gap
                        for later_row, later_parts, later_text in trailing_rows
                    )
                    if nearby_footer:
                        return current
                if has_trailing_noise or large_gap:
                    new_y1 = min(current.y1, row.y1 + pad)
                    if new_y1 < current.y1 - 0.5 and new_y1 - current.y0 >= 40.0:
                        return fitz.Rect(current.x0, current.y0, current.x1, new_y1)
                return current

        return current

    def typical_line_height_from_rows(rows: List[Tuple[Any, int, str]]) -> float:
        heights = [row.height for row, _parts, _text in rows if row.height > 0]
        if not heights:
            return 10.0
        heights = sorted(heights)
        return heights[len(heights) // 2]

    def _expand_far_side_to_connected_rows(current: Any) -> Any:
        search_rect = fitz.Rect(reference_clip)
        if direction == "above":
            search_rect.y1 = min(search_rect.y1, caption_rect.y0 - min_caption_gap)
            search_rect.y0 = max(search_rect.y0, current.y0 - far_max_expand)
        elif direction == "below":
            search_rect.y0 = max(search_rect.y0, caption_rect.y1 + min_caption_gap)
            search_rect.y1 = min(search_rect.y1, current.y1 + far_max_expand)
        else:
            return current
        if search_rect.width <= 1 or search_rect.height <= 1:
            return current

        rows = _group_rows(search_rect)
        if not rows:
            return current

        if direction == "above":
            selected_top = current.y0
            touched = False
            for row, part_count, text in sorted(rows, key=lambda item: item[0].y0, reverse=True):
                if row.y0 >= current.y1:
                    continue
                if row.y0 >= current.y0 - 0.5:
                    continue
                if row.y0 > selected_top + connected_row_gap:
                    continue
                gap = selected_top - row.y1
                if gap > connected_row_gap:
                    if touched:
                        break
                    continue
                if _looks_like_body_row(row, part_count, text):
                    break
                if not _looks_like_table_row(row, part_count, text):
                    break
                selected_top = min(selected_top, row.y0)
                touched = True
            if not touched or current.y0 - selected_top < 0.5:
                return current
            return fitz.Rect(
                current.x0,
                max(reference_clip.y0, selected_top - pad),
                current.x1,
                current.y1,
            )

        selected_bottom = current.y1
        touched = False
        for row, part_count, text in sorted(rows, key=lambda item: item[0].y0):
            if row.y1 <= current.y0:
                continue
            if row.y1 <= current.y1 + 0.5:
                continue
            if row.y1 < selected_bottom - connected_row_gap:
                continue
            gap = row.y0 - selected_bottom
            if gap > connected_row_gap:
                if touched:
                    break
                continue
            if _looks_like_body_row(row, part_count, text):
                break
            if not _looks_like_table_row(row, part_count, text):
                break
            selected_bottom = max(selected_bottom, row.y1)
            touched = True
        if not touched or selected_bottom - current.y1 < 0.5:
            return current
        return fitz.Rect(
            current.x0,
            current.y0,
            current.x1,
            min(reference_clip.y1, selected_bottom + pad),
        )

    trimmed_clip = _trim_far_side_body_prefix(clip)
    if not table_like_before_trim and not looks_like_table_text(trimmed_clip, text_lines):
        expanded_weak_clip = _expand_far_side_to_connected_rows(trimmed_clip)
        expanded_weak_clip = _expand_far_side_to_layout_row(expanded_weak_clip)
        if expanded_weak_clip == trimmed_clip:
            return clip
        clip = expanded_weak_clip
    else:
        clip = _expand_far_side_to_connected_rows(trimmed_clip)
        clip = _expand_far_side_to_layout_row(clip)
    clip = _trim_far_side_to_first_structured_row(clip)

    x0_bound = min(reference_clip.x0, clip.x0)
    x1_bound = max(reference_clip.x1, clip.x1)
    y0_bound = reference_clip.y0
    y1_bound = reference_clip.y1

    if direction == "above":
        y1_bound = max(y1_bound, caption_rect.y0 - min_caption_gap)
    elif direction == "below":
        y0_bound = min(y0_bound, caption_rect.y1 + min_caption_gap)

    probe = fitz.Rect(
        max(x0_bound, clip.x0 - max_expand),
        max(y0_bound, clip.y0 - max_expand),
        min(x1_bound, clip.x1 + max_expand),
        min(y1_bound, clip.y1 + max_expand),
    )
    if probe.width <= 1 or probe.height <= 1:
        return clip

    text_rect = None
    for line_rect, _font_size, text in text_lines:
        txt = (text or "").strip()
        if not txt:
            continue
        if _is_caption_like(txt):
            continue
        caption_overlap = line_rect & caption_rect
        if caption_overlap.width > 0 and caption_overlap.height > 0:
            continue
        inter = line_rect & probe
        if inter.width <= 0 or inter.height <= 0:
            continue
        if direction == "above" and line_rect.y1 <= clip.y0 + 0.5 and _looks_like_body_line(line_rect, txt):
            continue
        if direction == "below" and line_rect.y0 >= clip.y1 - 0.5 and _looks_like_body_line(line_rect, txt):
            continue
        text_rect = fitz.Rect(line_rect) if text_rect is None else text_rect | line_rect

    if text_rect is None:
        return clip

    new_x0 = max(probe.x0, min(clip.x0, text_rect.x0 - pad))
    new_y0 = max(probe.y0, min(clip.y0, text_rect.y0 - pad))
    new_x1 = min(probe.x1, max(clip.x1, text_rect.x1 + pad))
    new_y1 = min(probe.y1, max(clip.y1, text_rect.y1 + pad))

    if new_x1 - new_x0 < 1 or new_y1 - new_y0 < 1:
        return clip
    expanded_clip = fitz.Rect(new_x0, new_y0, new_x1, new_y1)
    return _trim_far_side_to_first_structured_row(expanded_clip)

# 字母上标脚注起始（"a These 19 languages..."）：学术表格常见格式，
# Qwen3-Omni Table 6/17 实测首行 size 5.5、紧贴表底。要求单个小写字母后
# 跟标点或空白再接内容，避免 "a.k.a." 这类无空格缩写误匹配。
_LETTER_NOTE_START_RE = re.compile(r"^[a-z][).]?\s+\S")
# 数字脚注起始（"2 Grouped with table caption..."）：Uni-Parser Table 1
# 实测尾注标记是独立小字号 span 但行 max-span 仍为 9pt，靠字号判不出来，
# 只能靠数字标记 + 顺序性（1→2→3）识别。限 1-2 位数字防误吞年份开头的正文。
# BUG-126：该正则同样命中 "7 Experimental details" 这类编号小节标题，
# 因此识别时必须再施加起始与递增约束（见 _table_note_rects）。
_DIGIT_NOTE_START_RE = re.compile(r"^(\d{1,2})[).]?\s+\S")


def _note_marker_key(text: str):
    """尾注标记的顺序键：字母取 ord、数字取 int；非标记返回 None。"""
    if _LETTER_NOTE_START_RE.match(text):
        return ord(text[0].lower())
    m = _DIGIT_NOTE_START_RE.match(text)
    if m:
        return int(m.group(1))
    return None


def _note_marker_kind(text: str):
    """尾注标记的命名空间：'letter' / 'digit' / None。

    BUG-128：字母正则 `^[a-z]` 会命中续行开头的英文冠词（"a random
    subset…"），数字正则也会命中字母块里的数字起始行；两个命名空间
    互不通用，异类起始行必须按普通续行处理，否则递增检查会误截断。
    """
    if _LETTER_NOTE_START_RE.match(text):
        return "letter"
    if _DIGIT_NOTE_START_RE.match(text):
        return "digit"
    return None


def _table_note_rects(clip: Any, text_lines: List) -> List[Any]:
    """仅关联贴近表底、同列的小字号显式尾注及紧邻续行。

    字号容差 1.5、总高上限 64：DeepSeek Table 4 实测续行 max-span 字号
    与首行差 0.72、总高 47.3pt。Qwen 的上标虽是 5.5pt，
    collect_text_lines 返回整行最大字号 7.3pt，不能据上标放宽整行阈值。
    """
    ordered = sorted(text_lines, key=lambda item: (item[0].y0, item[0].x0))
    notes = []
    note_size = None
    start_y = None
    first_line_text = ""
    last_marker_key = None
    block_kind = None
    marker_count = 0
    aborted = False
    for idx, (rect, size, text) in enumerate(ordered):
        text = (text or "").strip()
        if not text or rect.x0 < clip.x0 - 8 or rect.x1 > clip.x1 + 8:
            continue
        if not notes:
            if not (re.match(r"^(?:Notes?[.:]|注[：:])", text, re.I)
                    or _note_marker_key(text) is not None):
                continue
            # 首行窗口须覆盖「尾注块已整体在框内」的二次调用：trim/far_side
            # 用扩边后的 clip 重新推导豁免时，首行距框底可达 尾注块高 64pt
            # （Qwen T6 实测 54.3pt），51pt 窗口会把首行落在框外、豁免失效，
            # 尾注被反过来当正文裁掉（final y1 停在 741.2 的成因）。
            if not (clip.y1 - 84 <= rect.y0 <= clip.y1 + 12) or size > 10:
                continue
            # BUG-126：标记尾注块必须从 1 / a 开始，否则 "7 Experimental
            # details" 这类编号小节标题会被当成尾注首行并把正文吞进表框。
            first_key = _note_marker_key(text)
            if first_key is not None and first_key not in (1, ord("a")):
                continue
            notes.append(rect)
            note_size, start_y = size, rect.y0
            first_line_text = text
            last_marker_key = first_key
            block_kind = _note_marker_kind(text)
            marker_count = 1 if first_key is not None else 0
        else:
            marker_key = _note_marker_key(text)
            # BUG-129：首行不是标记（"Note:" / "注："开头）的块，续行里的
            # "a random…" / "95 percent…" 只是折行文字，不能计作标记，否则
            # 单标记续行限额会把整块判空。
            if first_key is None:
                marker_key = None
            # BUG-128：数字/字母标记是两个命名空间，异类起始行按普通续行
            # 处理——"a random subset…" 的冠词 a 不是数字块的新标记。
            elif (marker_key is not None and block_kind is not None
                    and _note_marker_kind(text) != block_kind):
                marker_key = None
            # BUG-129：字母块里非递增的 "a" 是冠词续行（单字母小写词只有 a），
            # 不是重复编号；a→c 之类的真跳号不受影响，仍按断序处理。
            elif (marker_key == ord("a") and block_kind == "letter"
                    and last_marker_key is not None
                    and marker_key != last_marker_key + 1):
                marker_key = None
            # BUG-126：续行若自带标记，必须严格递增（不再只在行框重叠时
            # 检查），否则正常间距的 1→8 跳号也会被接成尾注。
            if (marker_key is not None and last_marker_key is not None
                    and marker_key != last_marker_key + 1):
                aborted = True
                break
            # 轻微重叠通常是同行外来文字，不能跨过去继续桥接正文。
            # 仅 a→b→c / 1→2→3 等明确连续的脚注标记允许这种重叠；
            # Qwen T6/T17 的 c 行与 b 行 bbox 实测重叠 1.8pt。
            if rect.y0 < notes[-1].y1 - 1:
                overlap = notes[-1].y1 - rect.y0
                sequential_marker = (
                    marker_key is not None
                    and last_marker_key is not None
                    and marker_key == last_marker_key + 1
                )
                if not sequential_marker or overlap > 0.5 * min(rect.height, notes[-1].height):
                    break
            if (rect.y0 - notes[-1].y1 > 4 or abs(size - note_size) > 1.5
                    or rect.y1 - start_y > 64 or text.startswith(("•", "Table ", "Figure "))):
                break
            # BUG-127 / ADJ-014 / BUG-268：区分多条数字脚注、单条折行脚注与编号章节标题+正文。
            # 1) 若后续 64pt 高度与合法行距内存在连续递增标记（如 "2 ..."），则确认为多条脚注块，
            #    不因第 1 条折行 >= 5 行而提前中止把整块判空；
            # 2) 单标记块首行呈章节标题形态（Title Case 如 "1 Introduction." 或常见章节短语如
            #    "1 Experimental setup"）时，第 1 条明显正文句续行或满 2 行即中止；
            # 3) 真正的单条折行脚注句允许最多 4 行。
            if marker_key is None and marker_count == 1:
                has_next_marker = False
                if last_marker_key is not None:
                    prev_y1 = rect.y1
                    for look_rect, look_size, look_text in ordered[idx + 1:]:
                        look_text = (look_text or "").strip()
                        if not look_text or look_rect.x0 < clip.x0 - 8 or look_rect.x1 > clip.x1 + 8:
                            continue
                        if (look_rect.y0 - prev_y1 > 4 or abs(look_size - note_size) > 1.5
                                or look_rect.y1 - start_y > 64):
                            break
                        look_key = _note_marker_key(look_text)
                        if (
                            look_key is not None
                            and look_key == last_marker_key + 1
                            and (block_kind is None or _note_marker_kind(look_text) == block_kind)
                        ):
                            has_next_marker = True
                            break
                        prev_y1 = look_rect.y1
                if not has_next_marker:
                    stripped_first = first_line_text.strip()
                    heading_like = bool(
                        re.match(
                            r"^(?:\d+(?:\.\d+)*|[IVXLCDM]+)\.?\s+"
                            r"(?:[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){0,4}"
                            r"|[A-Z][a-z]+(?:\s+(?:and|of|for|in|on|to|the|setup|details|results|"
                            r"analysis|method|methods|overview|background|discussion|conclusion|"
                            r"conclusions|evaluation|experiments|implementation|appendix|"
                            r"introduction|related|work|limitations|future)){1,4})\.?$",
                            stripped_first,
                        )
                    )
                    if heading_like and (
                        len(notes) >= 2
                        or (stripped_first.endswith(".") and len(text) >= 25)
                    ):
                        aborted = True
                        break
                    if len(notes) >= 4:
                        aborted = True
                        break
            notes.append(rect)
            if marker_key is not None:
                last_marker_key = marker_key
                marker_count += 1
                if block_kind is None:
                    block_kind = _note_marker_kind(text)
    # BUG-126/127：单标记块只有在自然结束（行尽、间距/字号/高度守卫）时
    # 才成立；被跳号或续行限额截断的，说明后面跟着正文或另一组编号。
    if marker_count == 1 and aborted:
        return []
    return notes


def expand_clip_to_table_notes(
    clip: Any,
    text_lines: List,
    caption_rect: Optional[Any] = None,
    *,
    pad: float = 3.0,
) -> Any:
    """恢复表格底线外的显式注释，不扩大到随后的正文列表。

    caption_rect: 题注矩形。尾注是「表格自己的一部分」，题注在 Markdown 里
    单独渲染，不允许被拖进截图。判据只看尾注行本身是否压到题注——不用
    「回扩后整块 vs 题注」相交的粗判，因为 clip 本来就贴着题注边界，
    那样会把本来正常的回扩一起否掉。
    """
    notes = _table_note_rects(clip, text_lines)
    if not notes:
        return clip
    if caption_rect is not None and any(
        (note & caption_rect).get_area() > 0 for note in notes
    ):
        return clip
    grown = fitz.Rect(min(clip.x0, min(r.x0 for r in notes) - pad), clip.y0,
                      max(clip.x1, max(r.x1 for r in notes) + pad),
                      max(clip.y1, max(r.y1 for r in notes) + pad))
    if grown.height <= 1 or grown.width <= 1:
        return clip
    return grown


# 短脚注可以整行纳入以保住外框线；更高的正文块不跟着吞进来。
_BORDER_TEXT_EXTEND_LIMIT = 24.0


def _overlapping_text_lines(text_lines, x0, x1):
    lines = []
    for line_rect, _fs, _text in text_lines or []:
        if line_rect is None:
            continue
        if min(line_rect.x1, x1) - max(line_rect.x0, x0) <= 0.5:
            continue
        lines.append(line_rect)
    return lines


def _edge_inside_line(edge, line_rect) -> bool:
    return line_rect.y0 + 1e-3 < edge < line_rect.y1 - 1e-3


def _edge_inside_any(edge, lines) -> bool:
    return any(_edge_inside_line(edge, line) for line in lines)


def _short_line_past_rule(line_rect, rule_edge, *, toward_bottom: bool) -> bool:
    height = line_rect.y1 - line_rect.y0
    extra = (line_rect.y1 - rule_edge) if toward_bottom else (rule_edge - line_rect.y0)
    return height <= _BORDER_TEXT_EXTEND_LIMIT and extra <= _BORDER_TEXT_EXTEND_LIMIT


def _extend_through_short_lines(edge, lines, rule_edge, *, toward_bottom: bool):
    """边落在后续短行内部时，沿这些短行走到外侧，不穿过高正文。"""
    for _ in range(8):
        hosts = [
            line for line in lines
            if _edge_inside_line(edge, line)
            and _short_line_past_rule(line, rule_edge, toward_bottom=toward_bottom)
        ]
        if not hosts:
            return edge
        nxt = max(line.y1 for line in hosts) if toward_bottom else min(line.y0 for line in hosts)
        if abs(nxt - edge) <= 1e-3:
            return edge
        edge = nxt
    return edge


def _clear_bottom_edge(proposed, rule_y1, lines, clip_y1):
    """底边落到文字行内部时，改到行界上；保不住横线又不该吞正文时放弃扩展。"""
    if not _edge_inside_any(proposed, lines):
        return proposed
    stops = []
    for line in lines:
        if line.y0 >= rule_y1 - 0.05 and not _edge_inside_any(line.y0, lines):
            stops.append(line.y0)
        overlaps_rule = line.y0 < rule_y1 - 0.05
        if overlaps_rule and _short_line_past_rule(line, rule_y1, toward_bottom=True):
            far = _extend_through_short_lines(line.y1, lines, rule_y1, toward_bottom=True)
            if not _edge_inside_any(far, lines):
                stops.append(far)
    valid = [edge for edge in stops if edge >= rule_y1 - 0.05]
    if not valid:
        return clip_y1
    return min(valid)


def _clear_top_edge(proposed, rule_y0, lines, clip_y0):
    """顶边与底边对称。"""
    if not _edge_inside_any(proposed, lines):
        return proposed
    stops = []
    for line in lines:
        if line.y1 <= rule_y0 + 0.05 and not _edge_inside_any(line.y1, lines):
            stops.append(line.y1)
        overlaps_rule = line.y1 > rule_y0 + 0.05
        if overlaps_rule and _short_line_past_rule(line, rule_y0, toward_bottom=False):
            far = _extend_through_short_lines(line.y0, lines, rule_y0, toward_bottom=False)
            if not _edge_inside_any(far, lines):
                stops.append(far)
    valid = [edge for edge in stops if edge <= rule_y0 + 0.05]
    if not valid:
        return clip_y0
    return max(valid)


def _fit_border_edge_around_text(
    clip,
    new_y0,
    new_y1,
    top_rule_y0,
    bottom_rule_y1,
    text_lines,
    x0,
    x1,
):
    """调整补边，使外框线留在框内，且边不落在文字行内部。"""
    lines = _overlapping_text_lines(text_lines, x0, x1)
    if bottom_rule_y1 is not None and new_y1 > clip.y1:
        new_y1 = _clear_bottom_edge(new_y1, bottom_rule_y1, lines, clip.y1)
    if top_rule_y0 is not None and new_y0 < clip.y0:
        new_y0 = _clear_top_edge(new_y0, top_rule_y0, lines, clip.y0)
    return new_y0, new_y1


def expand_table_clip_to_border_rules(
    clip: Any,
    page: Any,
    text_lines: Optional[List[Tuple[Any, float, str]]] = None,
    *,
    max_gap: float = 4.0,
    pad: float = 1.5,
    min_rule_width: float = 0.55,
) -> Any:
    """把紧贴 clip 上/下边缘的表格横线（外框线）并入截图。

    Qwen3-Omni Table 6/17（底线距 clip 底 3.6pt）、Kimi Table 5（顶线距
    clip 顶 0.94pt）这类被文字收边排除掉的外框线会触发
    object_truncation/table_band_open 评审告警，且截图缺一条边。
    只并入水平方向与 clip 显著重叠、宽度达到 clip 55% 的横线；
    距离超过 max_gap 的线（多半属于下一个元素）不并入。

    硬约束：扩展不得切开文字行，也不得为此丢掉已经选中的外框线。
    行首在横线外侧时，把该侧收到行首（Qwen T6/T17 脚注在底线下方 0.9pt）。
    短行已经跨过原 clip 边，或字框压住横线时，收到行首会切字或丢线，
    改为纳入整行。与横线重叠的高正文不整段吞入，这一侧放弃扩展。
    """
    if fitz is None or clip.width <= 1 or clip.height <= 1:
        return clip
    page_rect = getattr(page, "rect", None)
    if page_rect is None:
        return clip
    x0 = min(clip.x0, page_rect.x1)
    x1 = max(clip.x1, page_rect.x0)
    min_w = (x1 - x0) * min_rule_width
    new_y0, new_y1 = clip.y0, clip.y1
    top_rule_y0 = None
    bottom_rule_y1 = None
    for d in page.get_drawings():
        rect = fitz.Rect(d["rect"])
        if rect.height > 2.5 or rect.width < min_w:
            continue
        horiz_overlap = min(rect.x1, x1) - max(rect.x0, x0)
        if horiz_overlap < min_w:
            continue
        if 0 <= clip.y0 - rect.y1 <= max_gap:
            new_y0 = min(new_y0, rect.y0 - pad)
            top_rule_y0 = rect.y0 if top_rule_y0 is None else min(top_rule_y0, rect.y0)
        if 0 <= rect.y0 - clip.y1 <= max_gap:
            new_y1 = max(new_y1, rect.y1 + pad)
            bottom_rule_y1 = rect.y1 if bottom_rule_y1 is None else max(bottom_rule_y1, rect.y1)

    new_y0, new_y1 = _fit_border_edge_around_text(
        clip,
        new_y0,
        new_y1,
        top_rule_y0,
        bottom_rule_y1,
        text_lines,
        x0,
        x1,
    )

    if new_y0 >= clip.y0:
        new_y0 = clip.y0
    if new_y1 <= clip.y1:
        new_y1 = clip.y1
    if new_y0 == clip.y0 and new_y1 == clip.y1:
        return clip
    # PyMuPDF 的空交集 Rect（x0>=x1）布尔值仍为 True，`or clip` 兜底不生效，
    # 必须显式判 is_empty；退化交集时回退原 clip 而非返回畸形框。
    clamped = fitz.Rect(clip.x0, new_y0, clip.x1, new_y1) & page_rect
    return clip if clamped.is_empty else clamped


def trim_table_clip_far_side_body(
    clip: Any,
    caption_rect: Any,
    text_lines: List[Tuple[Any, float, str]],
    direction: str,
    *,
    pad: float = 4.0,
    min_keep: float = 40.0,
) -> Any:
    """Drop a full-width body paragraph that follows a table on the far side."""
    if fitz is None or clip.width <= 1 or clip.height <= 1:
        return clip

    note_rects = _table_note_rects(clip, text_lines)
    questionnaire = looks_like_questionnaire_rows(clip, text_lines)

    def _has_sibling_cell(rect: Any) -> bool:
        for other, _font_size, text in text_lines:
            other_inter = other & clip
            if (
                other_inter.width < max(6.0, clip.width * 0.03)
                or other_inter.height <= 0
                or not _is_short_table_header_label(text)
            ):
                continue
            horizontal_overlap = min(rect.x1, other_inter.x1) - max(rect.x0, other_inter.x0)
            if horizontal_overlap > 0.5:
                continue
            vertical_overlap = min(rect.y1, other_inter.y1) - max(rect.y0, other_inter.y0)
            if vertical_overlap >= 0.65 * min(rect.height, other_inter.height):
                return True
        return False

    def _is_body(text: str, rect: Any) -> bool:
        if any((rect & note).get_area() >= 0.9 * rect.get_area() for note in note_rects):
            return False
        txt = (text or "").strip()
        if questionnaire and txt.endswith(("?", "？")):
            return False
        if not txt or re.match(r"^\s*(?:Table|Figure|Tab\.?|Fig\.?)\s+\S+", txt, re.I):
            return False
        words = txt.split()
        wide = rect.width >= clip.width * 0.55
        sentence_like = (
            len(txt) > 80
            or len(words) > 16
            or (len(txt) > 50 and txt.rstrip().endswith((".", "。", "!", "?", "；", ";")))
        )
        if not wide or not sentence_like:
            return False
        # 一行多个指标名可能以 Avg. 结尾，形似正文。同高的独立短单元格
        # 与指标名的大小写形态同时成立，才把该行保留为表头。
        title_words = sum(word[0].isupper() for word in words)
        return not (title_words >= len(words) * 2 / 3 and _has_sibling_cell(rect))

    if direction == "below":
        first_body = None
        for line_rect, _fs, text in sorted(text_lines, key=lambda item: item[0].y0):
            inter = line_rect & clip
            if inter.width <= 0 or inter.height <= 0:
                continue
            if line_rect.y0 <= caption_rect.y1 + 2.0:
                continue
            if _is_body(text, inter):
                first_body = line_rect
                break
        if first_body is None:
            return clip
        new_y1 = first_body.y0 - pad
        if new_y1 >= caption_rect.y1 + min_keep and new_y1 < clip.y1 - 0.5:
            return fitz.Rect(clip.x0, clip.y0, clip.x1, new_y1)
        return clip

    if direction == "above":
        last_body = None
        for line_rect, _fs, text in sorted(text_lines, key=lambda item: item[0].y0, reverse=True):
            inter = line_rect & clip
            if inter.width <= 0 or inter.height <= 0:
                continue
            if line_rect.y1 >= caption_rect.y0 - 2.0:
                continue
            if _is_body(text, inter):
                last_body = line_rect
                break
        if last_body is None:
            return clip
        new_y0 = last_body.y1 + pad
        if new_y0 <= caption_rect.y0 - min_keep and new_y0 > clip.y0 + 0.5:
            return fitz.Rect(clip.x0, new_y0, clip.x1, clip.y1)
        return clip

    return clip

def trim_table_far_side_section_heading(
    clip: Any,
    caption_rect: Any,
    direction: str,
    layout_text_blocks: Optional[List[Any]],
    text_lines: Optional[List[Tuple[Any, float, str]]],
    *,
    typical_line_h: Optional[float] = None,
    gap: float = 6.0,
    far_region_ratio: float = 0.40,
    min_height: float = 40.0,
) -> Any:
    """从表格 final 远端去掉紧跟表格的章节标题。

    Qwen3-Omni 等论文里，章节标题的编号（如 ``5.1.2`` / ``5.2`` / ``9.2``）
    常被 PDF 抽取拆到后续正文段落，留下无编号的短标题（``Performance of
    Audio→Text``），绕过所有“编号章节标题”过滤，被表格远端纳入截图。

    判别一个远端 ``title_`` 块是否为章节标题，使用两个稳定信号：

    - 它紧跟其后就是一整段满宽正文段落（章节标题后必有正文），而表格列表头
      其后是表格数据行而非段落；
    - 它远端方向没有窄的表格单元格行（否则它只是表格内部的小节行，而非尾部标题）。
    """
    if fitz is None or not layout_text_blocks:
        return clip
    if clip.width <= 1 or clip.height <= 1:
        return clip

    lh = typical_line_h if (typical_line_h and typical_line_h > 0) else 10.0
    para_tol = 3.0 * lh

    def _block_text(block: Any) -> str:
        units = getattr(block, "units", None) or []
        if units:
            return " ".join((getattr(unit, "text", "") or "").strip() for unit in units).strip()
        return ""

    titles: List[Tuple[Any, str]] = []
    paragraphs: List[Tuple[Any, str]] = []
    for block in layout_text_blocks:
        block_type = getattr(block, "block_type", "") or ""
        rect = getattr(block, "bbox", None)
        if rect is None:
            continue
        if block_type.startswith("title_"):
            titles.append((rect, _block_text(block)))
        elif block_type in ("paragraph_group", "list_group"):
            paragraphs.append((rect, _block_text(block)))
    if not titles or not paragraphs:
        return clip

    def _is_body_paragraph(rect: Any, text: str) -> bool:
        words = text.split()
        if len(words) < 8:
            return False
        if rect.width < 0.55 * clip.width:
            return False
        if re.match(r"^\s*\d+(?:\.\d+)+\s+\S", text):
            return True
        if re.search(r"[.!?。！？；;:,，]($|\s)", text):
            return True
        return False

    def _has_near_section_number(title_rect: Any, title_text: str) -> bool:
        if re.match(r"^\s*\d+(?:\.\d+)+\s+\S", title_text):
            return True
        for line_rect, _font_size, text in text_lines or []:
            s = (text or "").strip()
            if not re.match(r"^\d+(?:\.\d+)+$", s):
                continue
            overlap = min(line_rect.y1, title_rect.y1) - max(line_rect.y0, title_rect.y0)
            if overlap <= 0.35 * min(title_rect.height, line_rect.height):
                continue
            if line_rect.x1 <= title_rect.x0 + max(18.0, 1.5 * lh):
                return True
        return False

    def _followed_by_body(title_rect: Any) -> bool:
        for p, text in paragraphs:
            if not _is_body_paragraph(p, text):
                continue
            if p.width < 0.55 * clip.width:
                continue
            if direction == "below":
                gap = p.y0 - title_rect.y1
                if -0.5 * lh <= gap <= para_tol:
                    return True
            elif direction == "above":
                gap = title_rect.y0 - p.y1
                if -0.5 * lh <= gap <= para_tol:
                    return True
            elif title_rect.y0 - lh <= p.y0 <= title_rect.y1 + para_tol:
                return True
        return False

    def _has_same_row_table_context(title_rect: Any) -> bool:
        """标题同一横向行带是否存在并排的表格单元格。

        若有（如被误判为标题的表格最后一行 ``Generation RTF(...) 0.47 0.56``），
        说明它其实是表格行而非章节标题，应保留不裁。

        同时看左右两侧，以覆盖最右侧数据单元格被误判为标题的场景。
        章节编号（如 ``5.1.2``）需排除，以免误判真正的章节标题。
        """
        peer_cells = 0
        for line_rect, _font_size, text in text_lines or []:
            s = (text or "").strip()
            if not s:
                continue
            if re.match(r"^\d+(?:\.\d+)+$", s):
                continue
            overlap = min(line_rect.y1, title_rect.y1) - max(line_rect.y0, title_rect.y0)
            if overlap <= 0.5 * min(title_rect.height, line_rect.height):
                continue
            if line_rect.x1 > title_rect.x0 + 1 and line_rect.x0 < title_rect.x1 - 1:
                continue
            if line_rect.width >= 0.55 * clip.width and len(s.split()) >= 8:
                continue  # 宽长句是正文，不是并排表格单元格
            if line_rect.width >= 0.55 * clip.width:
                continue  # 宽行是正文段落，不是数据单元格
            if any(ch.isdigit() for ch in s) or len(s) <= 45:
                peer_cells += 1
        for block in layout_text_blocks or []:
            rect = getattr(block, "bbox", None)
            if rect is None:
                continue
            if rect is title_rect:
                continue
            text = _block_text(block)
            if not text or re.match(r"^\s*\d+(?:\.\d+)*\s*$", text):
                continue
            overlap = min(rect.y1, title_rect.y1) - max(rect.y0, title_rect.y0)
            if overlap <= 0.45 * min(title_rect.height, rect.height):
                continue
            if rect.x1 > title_rect.x0 + 1 and rect.x0 < title_rect.x1 - 1:
                continue
            if rect.width >= 0.55 * clip.width and len(text.split()) >= 8:
                continue
            if any(ch.isdigit() for ch in text) or len(text) <= 45:
                peer_cells += 1
        return peer_cells >= 1

    def _has_near_table_header_context(title_rect: Any) -> bool:
        row_centers: List[float] = []
        row_parts: List[int] = []
        for line_rect, _font_size, text in text_lines or []:
            s = (text or "").strip()
            if not s or re.match(r"^\d+(?:\.\d+)+$", s):
                continue
            inter = line_rect & clip
            if inter.width <= 0 or inter.height <= 0:
                continue
            if line_rect.width >= 0.55 * clip.width and len(s.split()) >= 8:
                continue
            if direction == "below":
                if not (title_rect.y0 - 0.5 * lh <= line_rect.y0 <= title_rect.y1 + 2.0 * lh):
                    continue
            else:
                if not (title_rect.y0 - 0.5 * lh <= line_rect.y0 <= title_rect.y1 + 2.5 * lh):
                    continue
            center = (line_rect.y0 + line_rect.y1) / 2.0
            matched = False
            for idx, existing in enumerate(row_centers):
                if abs(center - existing) <= 3.5:
                    row_parts[idx] += 1
                    matched = True
                    break
            if not matched:
                row_centers.append(center)
                row_parts.append(1)
        return any(parts >= 2 for parts in row_parts)

    def _is_section_heading_candidate(title_rect: Any, title_text: str) -> bool:
        if _has_same_row_table_context(title_rect):
            return False
        has_section_number = _has_near_section_number(title_rect, title_text)
        if has_section_number:
            return True
        if _has_near_table_header_context(title_rect):
            return False
        if _followed_by_body(title_rect):
            return True
        return False

    if direction == "below":
        cut: Optional[float] = None
        for title_rect, title_text in titles:
            inter = title_rect & clip
            if inter.width <= 0 or inter.height <= 0:
                continue
            if title_rect.y0 < clip.y0 + far_region_ratio * clip.height:
                continue
            if title_rect.y0 <= caption_rect.y1:
                continue
            if not _is_section_heading_candidate(title_rect, title_text):
                continue
            candidate = title_rect.y0 - gap
            if clip.y0 + min_height < candidate < clip.y1:
                cut = candidate if cut is None else min(cut, candidate)
        if cut is not None:
            return fitz.Rect(clip.x0, clip.y0, clip.x1, cut)
    elif direction == "above":
        cut = None
        for title_rect, title_text in titles:
            inter = title_rect & clip
            if inter.width <= 0 or inter.height <= 0:
                continue
            if title_rect.y1 > clip.y1 - far_region_ratio * clip.height:
                continue
            if title_rect.y1 >= caption_rect.y0:
                continue
            if not _is_section_heading_candidate(title_rect, title_text):
                continue
            candidate = title_rect.y1 + gap
            if clip.y0 < candidate < clip.y1 - min_height:
                cut = candidate if cut is None else max(cut, candidate)
        if cut is not None:
            return fitz.Rect(clip.x0, cut, clip.x1, clip.y1)

    return clip
