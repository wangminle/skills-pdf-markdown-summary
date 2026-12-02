#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Commit 13: 入口瘦身 - 核心入口模块

本模块提供 extract_pdf_assets 的核心入口点：
- parse_args(): 命令行参数解析
- main(): 主入口函数

架构说明：
- 本模块作为新的稳定 CLI 入口
- 调用 scripts/lib/ 下的模块化组件
- V0.3.1：主流程不再依赖 scripts-old/

使用方式：
    python -m scripts.core.extract_pdf_assets --pdf paper.pdf --preset robust

或通过兼容层：
    python scripts/extract_pdf_assets.py --pdf paper.pdf --preset robust
"""

from __future__ import annotations

import argparse
import logging
import math
import os
import sys
import tempfile
from contextlib import ExitStack
from typing import Any, Dict, List, Optional

# 确保 scripts 目录在 path 中
_scripts_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _scripts_dir not in sys.path:
    sys.path.insert(0, _scripts_dir)

# 从 lib 导入核心组件
from lib.env_priority import apply_preset_robust, get_env_str, parse_comma_list
from lib.extract_figures import extract_figures
from lib.extract_tables import extract_tables
from lib.figure_contexts import build_figure_contexts
from lib.layout_model import should_enable_layout_driven
from lib.models import AttachmentRecord, DocumentLayoutModel, GatheredText
from lib.output import (
    _pdf_content_hash16,
    get_unique_path,
    load_owned_prunable_images,
    prune_unindexed_images,
    publish_extraction_files,
    snapshot_prunable_images,
    staged_output_path,
    write_index_json,
    write_manifest,
)
from lib.assess import finalize_caption_inventory
from lib.text_extract import gather_structured_text, pre_validate_pdf, try_extract_text

# 日志系统
try:
    from lib.extraction_logger import configure_logging, get_logger, log_event

    _HAS_EXTRACTION_LOGGER = True
except ImportError:
    _HAS_EXTRACTION_LOGGER = False

    def configure_logging(level="INFO", **kwargs):
        logging.basicConfig(
            level=getattr(logging, level.upper(), logging.INFO),
            format="[%(levelname)s] %(message)s",
        )
        return "fallback"

    def get_logger(name):
        return logging.getLogger(name)

    def log_event(event_type, **kwargs):
        pass


logger = get_logger(__name__)


def _positive_int(value: str) -> int:
    """argparse type：整数且必须 > 0（DPI 等像素几何参数的下界守卫）。"""
    ivalue = int(value)
    if ivalue <= 0:
        raise argparse.ArgumentTypeError(f"必须是大于 0 的整数（当前 {value}）")
    return ivalue


def _positive_float(value: str) -> float:
    """argparse type：浮点数且必须 > 0（裁剪高度等几何参数的下界守卫）。

    同时拒绝 nan/inf：float("nan") 的比较恒为 False，只比较 <= 0 会放行，
    非有限值进入几何计算会产生不可预期的裁剪框。
    """
    fvalue = float(value)
    if not math.isfinite(fvalue) or fvalue <= 0:
        raise argparse.ArgumentTypeError(f"必须是大于 0 的有限数值（当前 {value}）")
    return fvalue


def build_parser_modular() -> argparse.ArgumentParser:
    """构建 extract_pdf_assets 的 argparse parser（供 parse 与 preset dest 映射共用）。"""
    p = argparse.ArgumentParser(
        description="Extract text and figure/table images from a PDF",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python scripts/extract_pdf_assets.py --pdf paper.pdf
  python scripts/extract_pdf_assets.py --pdf paper.pdf --preset robust
  python scripts/extract_pdf_assets.py --pdf paper.pdf --preset robust --debug-captions
""",
    )

    # === 输入/输出 ===
    p.add_argument("--pdf", required=True, help="Path to PDF file")
    p.add_argument("--preset", default=None, choices=["robust"], help="Parameter preset")
    p.add_argument("--out-text", default=None, help="Output text path (.txt)")
    p.add_argument("--out-dir", default=None, help="Output directory for PNGs")
    p.add_argument("--manifest", default=None, help="Output CSV manifest path")
    p.add_argument("--index-json", default=None, help="Output index.json path")
    p.add_argument(
        "--prune-images",
        action="store_true",
        default=True,
        help="Remove unindexed Figure_*/Table_* PNGs (default: enabled)",
    )
    p.add_argument("--no-prune-images", action="store_false", dest="prune_images")

    # === 渲染与裁剪（Figure） ===
    p.add_argument("--dpi", type=_positive_int, default=300, help="Render DPI")
    p.add_argument("--clip-height", type=_positive_float, default=650.0, help="Clip window height (pt)")
    p.add_argument("--margin-x", type=float, default=20.0, help="Horizontal margin (pt)")
    p.add_argument("--caption-gap", type=float, default=5.0, help="Gap between caption and crop (pt)")
    p.add_argument("--max-caption-chars", type=int, default=160, help="Max caption chars for filename")
    p.add_argument("--max-caption-words", type=int, default=12, help="Max words for filename")
    p.add_argument("--min-figure", type=int, default=1, help="Minimum figure number")
    p.add_argument("--max-figure", type=int, default=999, help="Maximum figure number")
    p.add_argument(
        "--include-figures",
        dest="include_figures",
        action="store_true",
        default=True,
        help="Enable figure extraction (default: enabled)",
    )
    p.add_argument(
        "--no-figures",
        dest="include_figures",
        action="store_false",
        help="Disable figure extraction",
    )

    # === Autocrop ===
    p.add_argument("--autocrop", action="store_true", default=False, help="Enable autocrop for figures")
    p.add_argument("--autocrop-pad", type=int, default=30, help="Autocrop padding (px)")
    p.add_argument("--autocrop-white-th", type=int, default=250, help="Autocrop white threshold")
    p.add_argument(
        "--autocrop-white-threshold",
        type=int,
        dest="autocrop_white_th",
        help="Alias of --autocrop-white-th",
    )

    # === 方向覆盖（Figure） ===
    p.add_argument("--below", default="", help="Figure ids to crop BELOW captions (e.g. 2,3,S1)")
    p.add_argument("--above", default="", help="Figure ids to crop ABOVE captions (e.g. 1,4)")
    p.add_argument("--allow-continued", action="store_true", default=False, help="Allow repeated-caption continuation items; structurally matched captionless table pages are recovered automatically")

    # === Phase A: text-trim ===
    p.add_argument("--text-trim", action="store_true", default=False, help="Enable text trim")
    p.add_argument("--text-trim-width-ratio", type=float, default=0.5, help="Text trim width ratio")
    p.add_argument("--text-trim-font-min", type=float, default=7.0, help="Min font size for masking")
    p.add_argument("--text-trim-font-max", type=float, default=16.0, help="Max font size for masking")
    p.add_argument("--text-trim-gap", type=float, default=6.0, help="Gap for text trim (pt)")
    p.add_argument("--adjacent-th", type=float, default=24.0, help="Adjacency threshold (pt)")

    # === Phase B: objects ===
    p.add_argument("--object-pad", type=float, default=8.0, help="Object padding (pt)")
    p.add_argument("--object-min-area-ratio", type=float, default=0.012, help="Min area ratio for object region")
    p.add_argument("--object-merge-gap", type=float, default=6.0, help="Object merge gap (pt)")

    # === Phase D: text-mask assisted autocrop ===
    p.add_argument("--autocrop-mask-text", action="store_true", default=False, help="Mask text for autocrop")
    p.add_argument("--mask-font-max", type=float, default=14.0, help="Max font size to mask")
    p.add_argument("--mask-width-ratio", type=float, default=0.5, help="Mask width ratio")
    p.add_argument("--mask-top-frac", type=float, default=0.6, help="Near-side fraction for mask")

    # === Safety ===
    p.add_argument("--no-refine", default="", help="Comma-separated figure ids to disable refinements")
    p.add_argument(
        "--refine-near-edge-only",
        action="store_true",
        default=True,
        help="Only adjust near-caption edge (default: enabled)",
    )
    p.add_argument(
        "--no-refine-near-edge-only",
        action="store_false",
        dest="refine_near_edge_only",
        help="Allow adjusting both edges during refinement",
    )

    # === 表格选项 ===
    p.add_argument(
        "--include-tables",
        dest="include_tables",
        action="store_true",
        default=True,
        help="Enable table extraction (default: enabled)",
    )
    p.add_argument("--no-tables", dest="include_tables", action="store_false", help="Disable table extraction")
    p.add_argument("--table-clip-height", type=_positive_float, default=520.0, help="Table clip height (pt)")
    p.add_argument("--table-margin-x", type=float, default=26.0, help="Table margin-x (pt)")
    p.add_argument("--table-caption-gap", type=float, default=6.0, help="Table caption gap (pt)")
    p.add_argument("--t-below", default="", help="Table ids to crop BELOW captions")
    p.add_argument("--t-above", default="", help="Table ids to crop ABOVE captions")
    p.add_argument("--table-autocrop", action="store_true", default=True, help="Enable table autocrop")
    p.add_argument("--no-table-autocrop", dest="table_autocrop", action="store_false", help="Disable table autocrop")
    p.add_argument("--table-autocrop-pad", type=int, default=20, help="Table autocrop padding (px)")
    p.add_argument("--table-adjacent-th", type=float, default=28.0, help="Table adjacency threshold (pt)")
    p.add_argument("--table-object-min-area-ratio", type=float, default=0.005, help="Table object min area ratio")
    p.add_argument("--table-object-merge-gap", type=float, default=4.0, help="Table object merge gap")

    # === 智能识别与版式驱动 ===
    p.add_argument(
        "--smart-caption-detection",
        action="store_true",
        default=True,
        help="Enable smart caption detection (default: enabled)",
    )
    p.add_argument("--no-smart-caption-detection", action="store_false", dest="smart_caption_detection")
    p.add_argument("--debug-captions", action="store_true", default=False, help="Print caption scoring details")
    p.add_argument("--debug-visual", action="store_true", default=False, help="Enable debug visualization output")
    p.add_argument(
        "--adaptive-line-height",
        action="store_true",
        default=True,
        help="Enable adaptive line height (default: enabled)",
    )
    p.add_argument("--no-adaptive-line-height", action="store_false", dest="adaptive_line_height")
    p.add_argument("--layout-driven", default="on", choices=["auto", "on", "off"], help="Layout driven mode")
    p.add_argument(
        "--layout-model-detail",
        default="blocks",
        choices=["summary", "blocks", "full"],
        help="Detail level for layout_model.json (summary/blocks/full; default: blocks)",
    )

    # === A1: Layout 语义区域后端（feature flag，默认关闭） ===
    p.add_argument(
        "--layout-backend",
        default=None,
        choices=["off", "pymupdf4llm"],
        help="Layout backend for semantic region extraction (default: off, "
        "env: PDF_SUMMARY_LAYOUT_BACKEND)",
    )

    # === 日志 ===
    p.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    p.add_argument("--log-file", default=None)
    p.add_argument("--log-jsonl", default=None)

    return p


def parse_args_modular(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """
    命令行参数解析。

    Args:
        argv: 命令行参数列表，默认使用 sys.argv[1:]

    Returns:
        argparse.Namespace
    """
    return build_parser_modular().parse_args(argv)


def main_modular(argv: Optional[List[str]] = None) -> int:
    """
    主入口函数。

    解析参数 → 文本提取 → 图像提取 → 写出索引
    """
    parser = build_parser_modular()
    args = parser.parse_args(argv)

    if getattr(args, "preset", None) == "robust":
        apply_preset_robust(args, argv=argv, parser=parser)

    pdf_path = os.path.abspath(args.pdf)
    if not os.path.exists(pdf_path):
        logger.error(f"PDF not found: {pdf_path}")
        return 1

    pdf_dir = os.path.dirname(pdf_path)
    pdf_stem = os.path.splitext(os.path.basename(pdf_path))[0]

    out_dir = os.path.abspath(args.out_dir or os.path.join(pdf_dir, "images"))
    out_text = os.path.abspath(args.out_text or os.path.join(pdf_dir, "text", f"{pdf_stem}.txt"))
    text_dir = os.path.dirname(out_text)
    gathered_json = os.path.join(text_dir, "gathered_text.json")

    index_json = os.path.abspath(args.index_json or os.path.join(out_dir, "index.json"))
    manifest_path = os.path.abspath(args.manifest) if args.manifest else None

    layout_model_json = os.path.join(out_dir, "layout_model.json")
    figure_contexts_json = os.path.join(out_dir, "figure_contexts.json")

    # 与 scripts-old 行为保持一致：默认开启结构化日志落盘到 out_dir/run.log.jsonl
    if getattr(args, "log_jsonl", None) is None:
        args.log_jsonl = os.path.join(out_dir, "run.log.jsonl")

    # 输出与日志路径必须在初始化文件 handler 前校验，避免追加日志也改动源 PDF。
    # 本入口会写的每一个固定名字的文件都要列进来：JSON 与文本是用 open("w") 写的，
    # 会穿透符号链接与硬链接，漏列任何一个都可能改写源 PDF（CHK-096、CHK-101）。
    from lib.output import validate_output_targets

    layout_backend_name = args.layout_backend
    if layout_backend_name is None:
        layout_backend_name = get_env_str("PDF_SUMMARY_LAYOUT_BACKEND", "off")
    layout_backend_enabled = bool(layout_backend_name) and layout_backend_name.lower() != "off"

    output_checks = [
        (out_dir, True, "输出目录"),
        (text_dir, True, "文本目录"),
        (out_text, False, "输出文本"),
        (index_json, False, "index JSON"),
        (layout_model_json if args.layout_driven != "off" else None, False, "布局 JSON"),
        (gathered_json, False, "结构化文本 JSON"),
        (figure_contexts_json, False, "图表上下文 JSON"),
        (manifest_path, False, "manifest CSV"),
        (args.log_file, False, "文本日志"),
        (args.log_jsonl, False, "JSONL 日志"),
    ]
    if layout_backend_enabled:
        output_checks.extend(
            (os.path.join(out_dir, name), False, label)
            for name, label in (
                ("layout_integration.json", "Layout 集成报告"),
                ("layout_pairing.json", "Layout 配对报告"),
                ("layout_refinement.json", "Layout 精修报告"),
            )
        )
    output_problems = validate_output_targets(output_checks, protected_paths=[pdf_path])
    if output_problems:
        for problem in output_problems:
            logger.error(problem)
        return 2

    source_hash = _pdf_content_hash16(pdf_path)
    if source_hash is None:
        logger.error(f"无法读取源 PDF: {pdf_path}")
        return 1

    import lib.text_extract as _text_extract

    scan_ctx = _text_extract.get_reusable_scan_context(pdf_path)
    scan_hash = scan_ctx.get("source_hash16") if scan_ctx is not None else None
    if scan_hash is not None and scan_hash != source_hash:
        logger.error(f"共享扫描后源 PDF 已变更: {pdf_path}")
        return 2

    run_id = configure_logging(level=args.log_level, log_file=args.log_file, log_jsonl=args.log_jsonl)

    try:
        os.makedirs(out_dir, exist_ok=True)
        preexisting_images = snapshot_prunable_images(out_dir)
        os.makedirs(text_dir, exist_ok=True)
    except OSError as e:
        logger.error(f"创建输出目录失败: {e}")
        return 2

    if scan_ctx is not None and scan_ctx.get("validation") is not None:
        validation = scan_ctx["validation"]
    else:
        validation = pre_validate_pdf(pdf_path)
    if not validation.is_valid:
        logger.error(f"PDF validation failed: {validation.errors}")
        return 1

    try:
        with ExitStack() as staging:
            stage_dir = staging.enter_context(tempfile.TemporaryDirectory(prefix=".pdf-assets-", dir=out_dir))
            staged_text = staging.enter_context(staged_output_path(out_text))
            staged_gathered = staging.enter_context(staged_output_path(gathered_json))
            staged_index = staging.enter_context(staged_output_path(index_json))
            staged_manifest = (
                staging.enter_context(staged_output_path(manifest_path)) if manifest_path else None
            )
            return _extract_and_publish(
                args, pdf_path, out_dir, out_text, gathered_json, index_json, manifest_path,
                source_hash, scan_ctx, validation, layout_backend_name, layout_backend_enabled,
                run_id, preexisting_images, stage_dir, staged_text, staged_gathered,
                staged_index, staged_manifest,
            )
    except OSError as exc:
        logger.error(f"写入输出文件失败: {exc}")
        return 2


def _extract_and_publish(
    args, pdf_path, out_dir, out_text, gathered_json, index_json, manifest_path,
    source_hash, scan_ctx, validation, layout_backend_name, layout_backend_enabled,
    run_id, preexisting_images, stage_dir, staged_text, staged_gathered,
    staged_index, staged_manifest,
) -> int:
    """在同卷暂存本轮提取，只有完整成功后才发布正式产物。"""
    import lib.text_extract as _text_extract
    from lib.pdf_backend import open_pdf

    layout_model_json = os.path.join(stage_dir, "layout_model.json")
    figure_contexts_json = os.path.join(stage_dir, "figure_contexts.json")
    text_sha256 = _text_extract.write_extracted_plain_text(pdf_path, staged_text)
    if text_sha256 is None:
        logger.error(f"无法写出纯文本: {out_text}")
        return 2

    layout_model: Optional[DocumentLayoutModel] = None
    enable_layout = False
    if args.layout_driven == "on":
        enable_layout = True
    elif args.layout_driven == "auto":
        enable_layout, _ = should_enable_layout_driven(pdf_path)
    elif args.layout_driven == "off":
        enable_layout = False

    shared_blocks = scan_ctx.get("native_blocks") if scan_ctx is not None else None
    precomputed_gathered = scan_ctx.get("gathered") if scan_ctx is not None else None

    if shared_blocks is None and precomputed_gathered is None and enable_layout:
        with open_pdf(pdf_path) as _shared_doc:
            shared_blocks = _text_extract.iter_native_text_blocks(_shared_doc)

    gather_debug = args.log_level == "DEBUG"
    if precomputed_gathered is not None:
        gathered_text = precomputed_gathered
        _text_extract.write_gathered_text_json(gathered_text, staged_gathered, debug=gather_debug)
    elif shared_blocks is not None:
        gathered_text = gather_structured_text(
            pdf_path, out_json=staged_gathered, debug=gather_debug, native_blocks=shared_blocks,
        )
    else:
        gathered_text = gather_structured_text(pdf_path, out_json=staged_gathered, debug=gather_debug)

    if enable_layout:
        detail_mode = getattr(args, "layout_model_detail", "blocks")
        layout_model = _text_extract.extract_text_with_format(
            pdf_path,
            out_json=layout_model_json,
            native_blocks=shared_blocks,
            include_details=(detail_mode != "summary"),
            include_units=(detail_mode != "summary"),
            full_text_export=(detail_mode == "full"),
            # 上面 gather 已给出文档级判定（含框线表格单元格剔除），版式模型直接复用
            text_layer_dual=bool(getattr(gathered_text, "is_dual_column", False)),
        )

    # === A1: Layout 语义区域后端（feature flag） ===
    layout_result = None
    layout_report = None
    if layout_backend_enabled:
        try:
            from lib.backends import get_backend
            from lib.layout_integration import build_integration_report

            backend = get_backend(layout_backend_name)
            if backend is not None:
                logger.info(
                    "Layout backend '%s' v%s enabled for %s",
                    backend.name, backend.version, pdf_path,
                )
                layout_result = backend.extract(pdf_path)
                logger.info(
                    "Layout extracted: %d pages, %d regions, %.3fs (cached=%s)",
                    len(layout_result.pages),
                    sum(len(pr.regions) for pr in layout_result.pages.values()),
                    layout_result.elapsed_sec,
                    layout_result.cached,
                )
            else:
                logger.warning(
                    "Layout backend '%s' not available, falling back to off",
                    layout_backend_name,
                )
        except Exception as e:
            logger.warning("Layout backend error: %s, falling back to off", e)

    below_figs = parse_comma_list(args.below)
    above_figs = parse_comma_list(args.above)
    no_refine_figs = parse_comma_list(args.no_refine)

    records: List[AttachmentRecord] = []
    # 渲染/落盘 I/O 硬失败收集：区别于质量存疑（review_required），
    # 任一渲染出口失败都必须让进程以非零退出码结束。
    render_failures: List[Dict[str, Any]] = []
    if getattr(args, "include_figures", True):
        records.extend(
            extract_figures(
                pdf_path=pdf_path,
                out_dir=stage_dir,
                dpi=args.dpi,
                clip_height=args.clip_height,
                margin_x=args.margin_x,
                caption_gap=args.caption_gap,
                max_caption_chars=args.max_caption_chars,
                max_caption_words=args.max_caption_words,
                min_figure=args.min_figure,
                max_figure=args.max_figure,
                autocrop=bool(args.autocrop),
                autocrop_pad_px=args.autocrop_pad,
                autocrop_white_threshold=args.autocrop_white_th,
                below_figs=below_figs,
                above_figs=above_figs,
                text_trim=bool(args.text_trim),
                text_trim_width_ratio=args.text_trim_width_ratio,
                text_trim_font_min=args.text_trim_font_min,
                text_trim_font_max=args.text_trim_font_max,
                text_trim_gap=args.text_trim_gap,
                adjacent_th=args.adjacent_th,
                object_pad=args.object_pad,
                object_min_area_ratio=args.object_min_area_ratio,
                object_merge_gap=args.object_merge_gap,
                autocrop_mask_text=bool(args.autocrop_mask_text),
                mask_font_max=args.mask_font_max,
                mask_width_ratio=args.mask_width_ratio,
                mask_top_frac=args.mask_top_frac,
                refine_near_edge_only=bool(args.refine_near_edge_only),
                no_refine_figs=no_refine_figs,
                allow_continued=bool(args.allow_continued),
                smart_caption_detection=bool(args.smart_caption_detection),
                debug_captions=bool(args.debug_captions),
                debug_visual=bool(args.debug_visual),
                adaptive_line_height=bool(args.adaptive_line_height),
                layout_model=layout_model,
                render_failures=render_failures,
            )
        )

    if getattr(args, "include_tables", True):
        t_below = parse_comma_list(args.t_below)
        t_above = parse_comma_list(args.t_above)
        # --no-refine 同时作用于 Figure 和 Table，保持与文档 2.1 节约定一致
        records.extend(
            extract_tables(
                pdf_path=pdf_path,
                out_dir=stage_dir,
                dpi=args.dpi,
                table_clip_height=args.table_clip_height,
                table_margin_x=args.table_margin_x,
                table_caption_gap=args.table_caption_gap,
                max_caption_chars=args.max_caption_chars,
                max_caption_words=args.max_caption_words,
                autocrop=bool(args.table_autocrop),
                autocrop_pad_px=args.table_autocrop_pad,
                autocrop_white_threshold=args.autocrop_white_th,
                t_below=t_below,
                t_above=t_above,
                text_trim=bool(args.text_trim),
                text_trim_width_ratio=args.text_trim_width_ratio,
                text_trim_font_min=args.text_trim_font_min,
                text_trim_font_max=args.text_trim_font_max,
                text_trim_gap=args.text_trim_gap,
                adjacent_th=args.table_adjacent_th,
                object_pad=args.object_pad,
                object_min_area_ratio=args.table_object_min_area_ratio,
                object_merge_gap=args.table_object_merge_gap,
                autocrop_mask_text=bool(args.autocrop_mask_text),
                mask_font_max=args.mask_font_max,
                mask_width_ratio=args.mask_width_ratio,
                mask_top_frac=args.mask_top_frac,
                refine_near_edge_only=bool(args.refine_near_edge_only),
                allow_continued=bool(args.allow_continued),
                smart_caption_detection=bool(args.smart_caption_detection),
                debug_captions=bool(args.debug_captions),
                debug_visual=bool(args.debug_visual),
                adaptive_line_height=bool(args.adaptive_line_height),
                layout_model=layout_model,
                no_refine_tables=no_refine_figs,
                render_failures=render_failures,
            )
        )

    build_figure_contexts(
        pdf_path,
        records,
        gathered_text=gathered_text,
        out_json=figure_contexts_json,
    )

    # === A1/A2/A3: Layout 后端开启时的影子报告 + 可选精修 ===
    pairing_results = None
    if layout_result is not None:
        # 统一从 records 提取 caption 候选：优先真实 caption_bbox，禁止用 final_bbox 冒充
        def _caption_candidates_for_pairing(with_kind: bool):
            out = []
            for r in records:
                page = getattr(r, "page", 0)
                text = getattr(r, "caption", "") or getattr(r, "caption_text", "") or ""
                bbox = getattr(r, "caption_bbox", None)
                kind = getattr(r, "kind", "figure")
                if not (page and text and bbox):
                    continue
                if with_kind:
                    out.append((page, text, bbox, kind))
                else:
                    out.append((page, text, bbox))
            return out

        # A1: Layout 集成报告
        try:
            from lib.layout_integration import build_integration_report

            figure_records = [r for r in records if getattr(r, "kind", "figure") == "figure"]
            table_records = [r for r in records if getattr(r, "kind", "") == "table"]
            caption_candidates = _caption_candidates_for_pairing(with_kind=False)

            layout_report = build_integration_report(
                layout_result=layout_result,
                legacy_figure_records=figure_records,
                legacy_table_records=table_records,
                caption_candidates=caption_candidates,
            )
            report_path = os.path.join(stage_dir, "layout_integration.json")
            import json as _json

            with open(report_path, "w", encoding="utf-8") as f:
                _json.dump(layout_report.to_dict(), f, ensure_ascii=False, indent=2)
            logger.info(
                "Layout integration report: %d conflicts, %d captions filtered -> %s",
                len(layout_report.conflicts),
                layout_report.captions_filtered,
                report_path,
            )
        except Exception as e:
            logger.warning("Layout integration report failed: %s", e)

        # A2: 全页配对与多框（结果供 A3 复用，避免重复配对）
        try:
            from lib.pairing import pair_layout_regions, pairing_report

            caption_candidates = _caption_candidates_for_pairing(with_kind=True)
            # 若 records 尚无 caption_bbox，退回 Layout 自带 caption_regions（传 None）
            pairing_results = pair_layout_regions(
                layout_result,
                caption_candidates if caption_candidates else None,
            )
            pair_report = pairing_report(pairing_results)

            pair_report_path = os.path.join(stage_dir, "layout_pairing.json")
            import json as _json2

            with open(pair_report_path, "w", encoding="utf-8") as f:
                _json2.dump(pair_report, f, ensure_ascii=False, indent=2)
            logger.info(
                "Layout pairing: %d pairs, %d multi-frame, %d duplicate groups -> %s",
                pair_report["total_pairs"],
                pair_report["multi_frame_count"],
                pair_report["duplicate_occupancy"]["n_groups"],
                pair_report_path,
            )
        except Exception as e:
            logger.warning("Layout pairing failed: %s", e)
            pairing_results = None

        # A3: 精修改造（复用 A2 pairing_results）
        if pairing_results is not None:
            try:
                from lib.pipeline import run_refinement_pipeline

                refinement_report = run_refinement_pipeline(
                    records=records,
                    pairing_results=pairing_results,
                    pdf_path=pdf_path,
                    out_dir=stage_dir,
                    dpi=args.dpi,
                    # --no-refine 的排除延续到 A3，否则被用户显式排除的 id
                    # 仍会被 Layout 候选覆盖（评审#3 P2）。
                    skip_idents=set(no_refine_figs),
                    render_failures=render_failures,
                )

                refine_report_path = os.path.join(stage_dir, "layout_refinement.json")
                import json as _json3

                with open(refine_report_path, "w", encoding="utf-8") as f:
                    _json3.dump(refinement_report.to_dict(), f, ensure_ascii=False, indent=2)
                logger.info(
                    "A3 refinement: %d/%d matched, %d refined, %d applied, %d kept legacy -> %s",
                    refinement_report.matched,
                    refinement_report.total_records,
                    refinement_report.refined,
                    refinement_report.applied,
                    refinement_report.kept_legacy,
                    refine_report_path,
                )
            except Exception as e:
                logger.warning("A3 refinement failed: %s", e)

    inventory = {}
    try:
        # 对账范围与用户显式开关一致：--no-figures/--no-tables 禁用的类型、
        # --min/--max-figure 收窄到范围外的编号都不算「缺失」，
        # 否则会凭空产出 inventory_gap PNG 与 review_required 条目。
        inventory_kinds = set()
        if getattr(args, "include_figures", True):
            inventory_kinds.add("figure")
        if getattr(args, "include_tables", True):
            inventory_kinds.add("table")
        inventory = finalize_caption_inventory(
            records,
            pdf_path,
            stage_dir,
            dpi=args.dpi,
            # 空集（全部类型都被禁用）是合法输入：传空集跳过全部补裁。
            # 不能写成 `or None`，那会把空集坍缩成 None 反而放开过滤。
            kinds=inventory_kinds,
            min_figure=getattr(args, "min_figure", None),
            max_figure=getattr(args, "max_figure", None),
            render_failures=render_failures,
        )
    except Exception as e:
        logger.warning("Caption inventory finalize failed: %s", e)

    if render_failures:
        # 渲染或落盘硬失败只记诊断，正式产物保持上一轮的版本。
        log_event(
            "render_failed",
            pdf=os.path.basename(pdf_path),
            message="render/save hard failures",
            count=len(render_failures),
            failures=render_failures,
        )
        logger.error(
            "Render/save failed for %d asset(s): %s",
            len(render_failures),
            "; ".join(f"{f['kind']} {f['id']} p{f['page']}" for f in render_failures),
        )
        return 1

    # 在覆盖 index.json 与规划目标路径之前先读取旧图归属：
    # 同 PDF 重跑时允许原位原子替换自身旧图，避免每次与旧图碰撞跳变为 *_1.png；
    # 他文档或外部手工放入的未归属文件仍通过 get_unique_path 避碰保护。
    owned_images = load_owned_prunable_images(index_json, pdf_path)

    # 先规划最终 PNG 名称，索引与清单只记录正式路径。
    replacements = [(staged_text, out_text), (staged_gathered, gathered_json)]
    new_files = []
    image_targets = {}
    reserved = {
        os.path.abspath(path)
        for path in (out_text, gathered_json, index_json, manifest_path, args.log_file, args.log_jsonl)
        if path
    }
    for root, directories, filenames in os.walk(stage_dir):
        directories.sort()
        for name in sorted(filenames):
            staged = os.path.join(root, name)
            target = os.path.join(out_dir, os.path.relpath(staged, stage_dir))
            if root == stage_dir and name.lower().endswith(".png"):
                target_abs = os.path.abspath(target)
                if (
                    target_abs in owned_images
                    and target_abs not in reserved
                    and os.path.lexists(target)
                ):
                    reserved.add(target_abs)
                    image_targets[staged] = target
                    replacements.append((staged, target))
                else:
                    target, _ = get_unique_path(target, reserved=reserved)
                    reserved.add(os.path.abspath(target))
                    image_targets[staged] = target
                    new_files.append((staged, target))
            else:
                replacements.append((staged, target))
    for record in records:
        if record.out_path:
            record.out_path = image_targets[record.out_path]
    write_manifest(records, staged_manifest)
    if staged_manifest is not None:
        replacements.append((staged_manifest, manifest_path))
    write_index_json(
        records,
        staged_index,
        pdf_path=pdf_path,
        preset=args.preset,
        run_id=run_id,
        log_jsonl=args.log_jsonl,
        layout_model=layout_model,
        validation=validation,
        inventory=inventory,
        text_file=out_text,
        text_sha256=text_sha256,
        expected_pdf_hash16=source_hash,
    )
    replacements.append((staged_index, index_json))
    publish_extraction_files(replacements, new_files)

    if args.prune_images:
        pruned = prune_unindexed_images(
            out_dir=out_dir,
            index_json_path=index_json,
            preexisting=preexisting_images,
            owned=owned_images,
        )
        if pruned:
            logger.info(f"Pruned {pruned} unindexed images")

    # 成功运行无条件写入 run_end：BUG-047 之后回退类事件只在「拒绝」时产生，
    # 验收门收紧（如 BUG-085 的 not polluted 门控）会让全部资产直接通过，
    # run.log.jsonl 静默变成 0 字节——「零回退」与「日志系统坏了」无法区分。
    # 固定写一条带统计的收尾事件，文件永不空，也保留顺带核对数量的能力。
    figures_n = sum(1 for r in records if str(getattr(r, "kind", "")).lower() == "figure")
    tables_n = sum(1 for r in records if str(getattr(r, "kind", "")).lower() == "table")
    log_event(
        "run_end",
        pdf=os.path.basename(pdf_path),
        message="extraction finished",
        figures=figures_n,
        tables=tables_n,
    )

    return 0


__all__ = [
    "parse_args",
    "main",
    "parse_args_modular",
    "main_modular",
    "AttachmentRecord",
    "DocumentLayoutModel",
    "GatheredText",
    "write_index_json",
    "write_manifest",
    "prune_unindexed_images",
    "pre_validate_pdf",
    "try_extract_text",
    "gather_structured_text",
    "build_figure_contexts",
]


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """
    命令行参数解析入口（模块化实现）。
    """
    return parse_args_modular(argv)


def main(argv: Optional[List[str]] = None) -> int:
    """
    主入口（模块化实现）。
    """
    return main_modular(argv)


if __name__ == "__main__":
    sys.exit(main())
