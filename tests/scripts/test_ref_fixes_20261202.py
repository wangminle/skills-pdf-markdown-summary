#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for 2026-12-02 design/2-ref extraction fixes.

Covers:
1. Wrapfigure / wraptable horizontal clamping (`limit_clip_for_wrapped_side_text`)
   and non-expansion guard in `refine_clip_x_range`.
2. Oversized / off-page pure-white unstroked canvas filtering in `collect_draw_items`.
3. Search-domain bounding in `objects_truncated_on_far_side`.
4. Standalone equation-number exclusion in `expand_clip_to_nearby_figure_title`.
5. Compact-table font-jump guards for wrapped prose tails and run-in headings
   in `refine_clip_to_table_band`, `expand_clip_to_nearby_table_header`, and
   `expand_table_clip_to_text_bounds`.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import fitz

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "skills" / "pdf-markdown-summary" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from lib.assess import objects_truncated_on_far_side
from lib.clip_limit import limit_clip_for_wrapped_side_text, refine_clip_x_range
from lib.extract_helpers import collect_draw_items
from lib.figure_post import expand_clip_to_nearby_figure_title
from lib.table_refine import (
    expand_clip_to_nearby_table_header,
    expand_table_clip_to_text_bounds,
    refine_clip_to_table_band,
)


def test_wrapfigure_right_clamps_left_wrapped_prose():
    page_rect = fitz.Rect(0, 0, 612, 792)
    caption = fitz.Rect(345.6, 167.1, 504.0, 188.0)
    clip = fitz.Rect(26.0, 10.0, 586.0, 161.1)
    text_lines = [
        (fitz.Rect(108.0, 84.3, 335.6, 94.2), 10.0, "een pre-training data volume and model performance."),
        (fitz.Rect(108.0, 95.2, 335.6, 105.2), 10.0, "Specifically, for data less than 100K, there is a consis-"),
        (fitz.Rect(108.0, 106.2, 335.6, 116.1), 10.0, "tent improvement in model performance correlating with"),
        (fitz.Rect(108.0, 128.1, 335.6, 138.1), 10.0, "mance shows noticeable fluctuations when the data vol-"),
        (fitz.Rect(108.0, 150.0, 299.0, 160.0), 10.0, "its top when the data volume increases to 300K."),
        (fitz.Rect(351.7, 86.7, 360.9, 92.8), 6.0, "69.8"),
    ]
    fig_objs = [fitz.Rect(350.0, 80.0, 505.0, 155.0)]
    clamped = limit_clip_for_wrapped_side_text(
        clip, caption, "above", page_rect, text_lines, object_rects=fig_objs,
    )
    assert clamped.x0 >= 339.0
    assert clamped.x0 <= 345.0
    assert clamped.x1 == clip.x1


def test_wraptable_left_clamps_right_wrapped_prose():
    page_rect = fitz.Rect(0, 0, 612, 792)
    caption = fitz.Rect(109.6, 564.3, 225.2, 574.3)
    clip = fitz.Rect(26.0, 572.3, 298.0, 792.0)
    text_lines = [
        (fitz.Rect(236.8, 573.9, 504.0, 583.8), 10.0, "ment synthetic methods to evaluate the quality of synthetic doc-"),
        (fitz.Rect(236.8, 595.8, 504.0, 605.7), 10.0, "ent methods while keeping the rendering elements consistent with"),
        (fitz.Rect(236.8, 606.7, 504.0, 616.7), 10.0, "DocSynth-300K. Consequently, the performance of pre-trained"),
        (fitz.Rect(236.8, 617.7, 504.0, 627.7), 10.0, "models is evaluated on downstream fine-tuning datasets. The com-"),
        (fitz.Rect(117.3, 589.7, 146.5, 597.1), 7.5, "DSSE200"),
    ]
    clamped = limit_clip_for_wrapped_side_text(
        clip, caption, "below", page_rect, text_lines, object_rects=[fitz.Rect(114.0, 577.0, 222.0, 647.0)],
    )
    assert clamped.x1 <= 233.0
    assert clamped.x1 >= 227.0
    assert clamped.x0 == clip.x0


def test_wraptable_left_counts_prose_referencing_table_and_caption_band_lines():
    """DocLayout-YOLO p12 Table 7: right-side wrapped prose contains a sentence starting with 'Table 7.'"""
    page_rect = fitz.Rect(0, 0, 612, 792)
    caption = fitz.Rect(108.0, 215.5, 266.4, 236.5)
    clip = fitz.Rect(26.0, 242.5, 586.0, 762.5)
    text_lines = [
        (fitz.Rect(276.4, 223.1, 504.0, 233.1), 10.0, "ture dataset comprising 9,082 training images and 2,232"),
        (fitz.Rect(276.4, 245.0, 504.0, 255.0), 10.0, "book, Market Analysis, and Financial. The distribution"),
        (fitz.Rect(276.4, 256.0, 504.0, 265.9), 10.0, "and sources of documents in each subset are detailed in"),
        (fitz.Rect(276.4, 266.9, 504.0, 276.9), 10.0, "Table 7. The instances of each document component cat-"),
    ]
    clamped = limit_clip_for_wrapped_side_text(
        clip, caption, "below", page_rect, text_lines, object_rects=[fitz.Rect(112.9, 239.4, 261.5, 288.0)],
    )
    assert clamped.x1 <= 273.0
    assert clamped.x1 >= 268.0


def test_wrap_clamp_skips_when_object_spans_both_sides():
    page_rect = fitz.Rect(0, 0, 612, 792)
    caption = fitz.Rect(350.0, 200.0, 500.0, 215.0)
    clip = fitz.Rect(26.0, 50.0, 586.0, 194.0)
    text_lines = [
        (fitz.Rect(108.0, 80.0, 330.0, 90.0), 10.0, "This is a full paragraph line on the left side."),
        (fitz.Rect(108.0, 95.0, 330.0, 105.0), 10.0, "Another paragraph line aligned on the left side."),
        (fitz.Rect(108.0, 110.0, 330.0, 120.0), 10.0, "Third paragraph line aligned on the left side."),
    ]
    spanning_image = [fitz.Rect(100.0, 75.0, 500.0, 185.0)]
    clamped = limit_clip_for_wrapped_side_text(
        clip, caption, "above", page_rect, text_lines, object_rects=spanning_image,
    )
    assert clamped == clip


def test_refine_clip_x_range_does_not_expand_past_incoming_wrap_clip():
    page_rect = fitz.Rect(0, 0, 612, 792)
    incoming = fitz.Rect(399.0, 515.0, 586.0, 650.5)
    caption = fitz.Rect(405.0, 656.5, 504.0, 677.4)
    objs = [fitz.Rect(405.3, 515.5, 460.6, 650.0)]
    refined = refine_clip_x_range(
        incoming, caption, "above", objs, [], page_rect,
        x_margin=26.0, min_width_ratio=0.30,
    )
    assert refined.x0 >= incoming.x0 - 0.1
    assert refined.x1 <= incoming.x1 + 0.1


def test_collect_draw_items_filters_oversized_or_offpage_white_canvas():
    page = SimpleNamespace(
        rect=fitz.Rect(0, 0, 612, 792),
        number=2,
        get_drawings=lambda: [
            # Oversized off-page pure white fill (DocLayout-YOLO p3 style) -> filtered
            {"rect": (-80.8, 140.4, 545.9, 767.1), "type": "f", "color": None, "fill": (1.0, 1.0, 1.0)},
            # Normal in-page white chart background (20% page area) -> preserved
            {"rect": (82.2, 70.9, 513.0, 298.1), "type": "f", "color": None, "fill": (1.0, 1.0, 1.0)},
            # Stroked white box -> preserved
            {"rect": (10.0, 10.0, 600.0, 700.0), "type": "fs", "color": (0.0, 0.0, 0.0), "fill": (1.0, 1.0, 1.0)},
            # Normal colored graphic -> preserved
            {"rect": (120.0, 400.0, 480.0, 520.0), "type": "f", "color": None, "fill": (0.9, 0.9, 0.95)},
        ],
    )
    items = collect_draw_items(page)
    rects = [it.rect for it in items]
    assert len(rects) == 3
    assert all(r.x0 >= 0.0 for r in rects)


def test_objects_truncated_clamps_to_search_domain():
    # White canvas from Figure 10 extending past Figure 10's caption into Figure 11
    final_bbox = [126.7, 248.9, 485.7, 466.5]
    search_bbox = [26.0, 248.9, 586.0, 462.5]
    oversized_obj = [[128.7, 246.3, 483.5, 534.7]]
    assert not objects_truncated_on_far_side(
        final_bbox, search_bbox, oversized_obj, "above", ink_probe=lambda _b: True,
    )
    # Genuine truncation strictly inside search_bbox still triggers
    truncated_final = [126.7, 300.0, 485.7, 466.5]
    assert objects_truncated_on_far_side(
        truncated_final, search_bbox, oversized_obj, "above", ink_probe=lambda _b: True,
    )


def test_expand_figure_title_ignores_standalone_equation_numbers():
    original_clip = fitz.Rect(399.0, 460.0, 586.0, 650.5)
    limited_clip = fitz.Rect(399.0, 515.5, 511.1, 650.5)
    text_lines = [
        (fitz.Rect(492.4, 484.9, 504.0, 494.8), 10.0, "(2)"),
        (fitz.Rect(492.4, 501.6, 504.0, 511.5), 10.0, "(3)"),
    ]
    out = expand_clip_to_nearby_figure_title(
        original_clip, limited_clip, text_lines, "above", page_rect=fitz.Rect(0, 0, 612, 792),
    )
    assert out == limited_clip


def test_compact_table_stops_before_larger_font_prose_tail_and_runin_heading():
    caption = fitz.Rect(167.4, 589.7, 427.6, 601.8)
    search_clip = fitz.Rect(26.0, 350.0, 569.3, 583.7)
    text_lines = [
        # Larger-font (10.9pt) run-in heading + prose paragraph above compact (7.0pt) table
        (fitz.Rect(70.9, 378.1, 150.4, 389.1), 11.0, "In-house-Chart:"),
        (fitz.Rect(160.0, 378.3, 525.8, 389.2), 10.9, "We further construct an in-house chart benchmark for evaluating"),
        (fitz.Rect(70.9, 446.0, 524.4, 457.0), 11.0, "data table and the ground truth data table are normalized to a uniform markdown format to"),
        (fitz.Rect(70.9, 459.6, 232.2, 470.5), 10.9, "eliminate expression ambiguities."),
        # Compact table (7.0pt)
        (fitz.Rect(319.1, 487.2, 350.5, 495.1), 7.3, "RMS-F1"),
        (fitz.Rect(209.4, 492.1, 237.6, 499.1), 7.0, "Methods"),
        (fitz.Rect(291.7, 496.5, 315.7, 503.5), 7.0, "Overall"),
        (fitz.Rect(336.2, 496.5, 346.2, 503.5), 7.0, "EN"),
        (fitz.Rect(371.1, 496.5, 381.5, 503.5), 7.0, "ZH"),
        (fitz.Rect(209.4, 510.4, 254.1, 517.4), 7.0, "TinyChart [65]"),
        (fitz.Rect(294.1, 510.4, 313.3, 517.4), 7.0, "0.2159"),
        (fitz.Rect(331.6, 510.4, 350.8, 517.4), 7.0, "0.4726"),
        (fitz.Rect(366.7, 510.4, 385.9, 517.4), 7.0, "0.0876"),
        (fitz.Rect(209.4, 518.8, 237.8, 525.8), 7.0, "GOT [21]"),
        (fitz.Rect(294.1, 518.8, 313.3, 525.8), 7.0, "0.3160"),
        (fitz.Rect(331.6, 518.8, 350.8, 525.8), 7.0, "0.1100"),
        (fitz.Rect(366.7, 518.8, 385.9, 525.8), 7.0, "0.4190"),
    ]
    band, changed = refine_clip_to_table_band(search_clip, caption, text_lines, "above")
    assert changed
    assert band.y0 >= 475.0, f"Table band leaked into prose tail: {band}"

    table_clip = fitz.Rect(204.5, 481.2, 398.9, 584.0)
    hdr = expand_clip_to_nearby_table_header(search_clip, table_clip, text_lines, caption, "above")
    assert hdr.y0 >= table_clip.y0 - 0.5, f"Prose misdetected as clipped header: {hdr}"

    expanded = expand_table_clip_to_text_bounds(table_clip, search_clip, caption, text_lines, "above")
    assert expanded.y0 >= 475.0, f"expand_table_clip_to_text_bounds pulled in prose tail: {expanded}"
