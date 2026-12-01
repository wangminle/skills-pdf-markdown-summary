#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Prepare PDF assets for Agent-written summaries.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime
from typing import List, Optional

_scripts_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _scripts_dir not in sys.path:
    sys.path.insert(0, _scripts_dir)


def _index_items(index_data: dict) -> list:
    """index.json 里的资产条目：新格式 items，旧格式 figures/tables 分开。"""
    items = index_data.get("items")
    if isinstance(items, list):
        return items
    merged = []
    for key in ("figures", "tables"):
        part = index_data.get(key)
        if isinstance(part, list):
            merged.extend(part)
    return merged


def _check_text_belongs_to_pdf(text_path: str, pdf_path: str, index_meta: dict) -> str:
    """纯文本是否属于这份 PDF；不属于时返回中文原因。

    索引登记的 text_file 缺省时（旧索引）只做内容核对：取首页前几条足够长的
    文本行，规范化后必须能在纯文本里找到至少一条。登记了文件名也同样核对内容，
    避免同名的另一份文档的文本被当成当前产物（BUG-243）。
    """
    recorded = index_meta.get("text_file")
    if isinstance(recorded, str) and recorded.strip():
        if os.path.basename(text_path) != os.path.basename(recorded):
            return (
                f"纯文本 {text_path} 与索引登记的 {recorded} 不是同一份，"
                f"请用 --text-path 指向该索引对应的文本"
            )
    try:
        from lib.pdf_backend import open_pdf

        probes: List[str] = []
        with open_pdf(pdf_path) as doc:
            page_limit = min(len(doc), 3) if len(doc) else 0
            for pno in range(page_limit):
                page_text = doc[pno].get_text("text") if pno < len(doc) else ""
                for line in page_text.splitlines():
                    compact = "".join(line.split())
                    if len(compact) >= 12:
                        probes.append(compact)
                    if len(probes) >= 3:
                        break
                if len(probes) >= 3:
                    break
        with open(text_path, "r", encoding="utf-8", errors="ignore") as fh:
            text = fh.read(500000)
    except OSError as exc:
        return f"无法读取纯文本或源 PDF（{exc}）"
    except Exception as exc:
        print(
            f"WARNING: 无法核对纯文本与源 PDF（{exc}），继续复用",
            file=sys.stderr,
        )
        return ""
    normalized = "".join(text.split())
    if probes and not any(probe[:30] in normalized for probe in probes):
        return f"纯文本 {text_path} 与源 PDF 内容不一致"
    return ""


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Prepare PDF text and figure assets for summary writing.")
    parser.add_argument("--pdf", required=True, help="Path to the source PDF")
    parser.add_argument("--preset", default="robust", choices=["robust"])
    parser.add_argument("--allow-continued", action="store_true", default=False, help="Allow repeated-caption continuation items; structurally matched captionless table pages are recovered automatically")
    parser.add_argument("--out-dir", default=None, help="Output image directory")
    parser.add_argument("--text-path", default=None, help="Prepared plain-text path")
    parser.add_argument(
        "--layout-model-detail",
        default=None,
        choices=["summary", "blocks", "full"],
        help="Detail level for layout_model.json (summary/blocks/full; 省略时资产提取按 blocks 导出)",
    )
    parser.add_argument(
        "--layout-backend",
        default=None,
        choices=["off", "pymupdf4llm"],
        help="Optional layout backend (off/pymupdf4llm); 省略时沿用环境变量 PDF_SUMMARY_LAYOUT_BACKEND",
    )
    parser.add_argument(
        "--reuse-existing",
        action="store_true",
        help="Reuse an existing index.json and text file instead of extracting again",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    pdf_path = os.path.abspath(args.pdf)
    if not os.path.exists(pdf_path):
        print(f"PDF not found: {pdf_path}", file=sys.stderr)
        return 1

    pdf_dir = os.path.dirname(pdf_path)
    stem = os.path.splitext(os.path.basename(pdf_path))[0]
    out_dir = os.path.abspath(args.out_dir or os.path.join(pdf_dir, "images"))
    text_path = os.path.abspath(args.text_path or os.path.join(pdf_dir, "text", stem + ".txt"))

    if args.reuse_existing:
        index_path = os.path.join(out_dir, "index.json")
        missing = [
            path
            for path in (index_path, text_path)
            if not os.path.exists(path)
        ]
        if missing:
            print(f"Cannot reuse summary assets; missing: {', '.join(missing)}", file=sys.stderr)
            return 1
        not_files = [
            path
            for path in (index_path, text_path)
            if not os.path.isfile(path)
        ]
        if not_files:
            print(
                f"Cannot reuse summary assets; not a regular file: {', '.join(not_files)}",
                file=sys.stderr,
            )
            return 1
        from lib.output import validate_output_targets

        path_problems = validate_output_targets(
            [(out_dir, True, "输出目录"), (text_path, False, "纯文本")],
            protected_paths=[pdf_path],
        )
        if path_problems:
            print(f"Cannot reuse summary assets; {path_problems[0]}", file=sys.stderr)
            return 1
        # 存在性不够：默认 out_dir 是 <pdf_dir>/images，同目录放第二份 PDF 时
        # 上一份的 index.json 依然「存在」，会被静默当成当前 PDF 的产物复用。
        # 用 index.json 里记录的源 PDF 名核对，串档时直接报错而不是给出
        # 属于另一篇文档的文本与图片。
        try:
            with open(index_path, "r", encoding="utf-8") as fh:
                index_data = json.load(fh)
            if not isinstance(index_data, dict) or not isinstance(index_data.get("meta"), dict):
                raise ValueError("index.json 缺少有效的 meta 对象")
            index_meta = index_data["meta"]
        except (OSError, ValueError, TypeError) as exc:
            print(f"Cannot reuse summary assets; unreadable {index_path}: {exc}", file=sys.stderr)
            return 1
        indexed_pdf = index_meta.get("pdf")
        current_pdf = os.path.basename(pdf_path)
        if indexed_pdf != current_pdf:
            print(
                f"Refusing to reuse assets of another PDF: {index_path} was built from "
                f"'{indexed_pdf}', not '{current_pdf}'. Use --out-dir to separate them, "
                f"or drop --reuse-existing.",
                file=sys.stderr,
            )
            return 1
        indexed_hash = index_meta.get("pdf_hash")
        if not isinstance(indexed_hash, str) or not indexed_hash.startswith("sha256:"):
            print(f"Cannot reuse summary assets; missing PDF hash in {index_path}", file=sys.stderr)
            return 1
        expected_digest = indexed_hash.removeprefix("sha256:")
        if len(expected_digest) != 16 or any(ch not in "0123456789abcdef" for ch in expected_digest):
            print(f"Cannot reuse summary assets; invalid PDF hash in {index_path}", file=sys.stderr)
            return 1
        hasher = hashlib.sha256()
        try:
            with open(pdf_path, "rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    hasher.update(chunk)
        except OSError as exc:
            print(f"Cannot reuse summary assets; unreadable PDF {pdf_path}: {exc}", file=sys.stderr)
            return 1
        if hasher.hexdigest()[:16] != expected_digest:
            print(f"Refusing to reuse assets from a different PDF revision: {index_path}", file=sys.stderr)
            return 1
        # 索引里的图片必须在盘上：缺图的索引不能报「素材已就绪」。
        missing_assets = []
        for item in _index_items(index_data):
            rel = item.get("current_file") or item.get("file") or ""
            if not rel:
                continue
            asset_path = rel if os.path.isabs(rel) else os.path.join(out_dir, rel)
            if not os.path.isfile(asset_path):
                missing_assets.append(asset_path)
        if missing_assets:
            print(
                "Cannot reuse summary assets; missing files: "
                + ", ".join(missing_assets[:5]),
                file=sys.stderr,
            )
            return 1
        text_problem = _check_text_belongs_to_pdf(text_path, pdf_path, index_meta)
        if text_problem:
            print(f"Cannot reuse summary assets; {text_problem}", file=sys.stderr)
            return 1
    else:
        from core.extract_pdf_assets import main as extract_main

        extraction_args = [
            "--pdf", pdf_path,
            "--preset", args.preset,
            "--out-dir", out_dir,
            "--out-text", text_path,
        ]
        if args.allow_continued:
            extraction_args.append("--allow-continued")
        if args.layout_model_detail:
            extraction_args.extend(["--layout-model-detail", args.layout_model_detail])
        if args.layout_backend:
            extraction_args.extend(["--layout-backend", args.layout_backend])

        exit_code = extract_main(extraction_args)
        if exit_code != 0:
            return exit_code

    today = datetime.now().strftime("%Y%m%d")
    print("Summary assets prepared.")
    print(f"Read text: {text_path}")
    print(f"Inspect images: {out_dir}")
    # 不要把建议路径指回源 PDF 目录：benchmark 等只读目录会让后续写盘失败。
    print(f"Suggested summary: {os.path.join(os.getcwd(), stem + '_阅读摘要-' + today + '.md')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
