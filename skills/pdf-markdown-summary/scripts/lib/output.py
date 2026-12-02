#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Commit 05: 输出与索引管理

从 extract_pdf_assets.py 抽离的输出和索引相关代码。

包含：
- write_manifest: 写入 CSV 清单
- load_index_json_items: 加载 index.json 中的 items
- prune_unindexed_images: 清理未索引的图片
- get_unique_path: 获取唯一文件路径（处理文件名碰撞）
- write_index_json: 写入扩展版 index.json
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import os
import shutil
import tempfile
from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, Iterator, List, Optional, Set, Tuple
from uuid import uuid4

# 避免循环导入
if TYPE_CHECKING:
    from .models import (
        AttachmentRecord,
        DocumentLayoutModel,
        PDFValidationResult,
        QualityIssue,
    )

# 模块日志器
logger = logging.getLogger(__name__)


def _relative_output_path(out_path: str, base_dir: str) -> str:
    if not out_path:
        return ""
    return os.path.relpath(os.path.abspath(out_path), base_dir).replace('\\', '/')

def save_pixmap_clean(pix: Any, out_path: str) -> None:
    """先写入同目录临时文件，成功且非空后再原子替换目标。

    PyMuPDF 的 Pixmap.save 会先创建目标再写数据。若直接写到已有 PNG 上，
    失败会把有效旧图截成 0 字节甚至删掉。临时文件失败只清理临时文件，
    已有目标保持原字节；成功后用 os.replace 替换。空文件视为失败。
    """
    directory = os.path.dirname(os.path.abspath(out_path)) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".pixmap-", suffix=".png", dir=directory)
    os.close(fd)
    try:
        pix.save(tmp_path)
        if os.path.getsize(tmp_path) == 0:
            raise OSError(f"pixmap save produced an empty file: {out_path}")
        os.replace(tmp_path, out_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def _nearest_existing_ancestor(path: str) -> Optional[str]:
    """返回 path 最近的存在祖先（文件或目录）；全部不存在时返回 None。"""
    parent = os.path.dirname(os.path.abspath(path))
    while parent:
        if os.path.exists(parent):
            return parent
        new_parent = os.path.dirname(parent)
        if new_parent == parent:
            return None
        parent = new_parent
    return None


def validate_output_targets(checks, *, protected_paths=None) -> List[str]:
    """校验输出路径与已存在的文件/目录是否类型冲突（写盘前前置检查）。

    Args:
        checks: (path, expect_dir, label) 序列。
            - expect_dir=True：该路径必须是目录，已存在同名文件即冲突；
            - expect_dir=False：该路径必须是文件，已存在同名目录即冲突。
        protected_paths: 禁止覆盖的源路径（如输入 PDF）。任一输出与之同
            一路径身份时直接报错，避免把原件写成 Markdown/文本；符号链接、
            硬链接与已存在文件均按真实路径或设备/inode 身份识别。
        除目标自身外，还会沿父链找到最近的存在祖先：若该祖先是文件，
        则任何 makedirs/open 都只会在写盘阶段抛裸 FileExistsError，
        这里提前报告。多个输出之间若为同一路径身份，也一并拒绝。

    Returns:
        中文错误信息列表；空列表表示全部通过。
    """
    problems: List[str] = []
    protected_list = [p for p in (protected_paths or []) if p]
    protected_real = {
        os.path.realpath(os.path.abspath(p)) for p in protected_list
    }
    protected_ids = set()
    for protected in protected_list:
        try:
            st = os.stat(protected)
            protected_ids.add((st.st_dev, st.st_ino))
        except OSError:
            continue
    seen_files: Dict[str, str] = {}
    seen_dirs: Dict[str, str] = {}
    seen_output_ids: Dict[Tuple[int, int], str] = {}
    for path, expect_dir, label in checks:
        if not path:
            continue
        abs_path = os.path.abspath(path)
        real_path = os.path.realpath(abs_path)
        file_id = None
        try:
            st = os.stat(path)
            file_id = (st.st_dev, st.st_ino)
        except OSError:
            pass
        if real_path in protected_real or file_id in protected_ids:
            problems.append(f"{label}不能与源文件相同: {path}")
        if expect_dir:
            # 多个目录目标指向同一路径是合法用法（如 --out-dir out 与
            # --out-text out/paper.txt 推出同一个文本目录），不能按文件
            # 互撞处理；只有与文件目标同路径才是真冲突。
            previous_label = seen_files.get(real_path)
            if file_id is not None and previous_label is None:
                previous_label = seen_output_ids.get(file_id)
            if previous_label is not None:
                problems.append(f"{label}与{previous_label}指向同一路径: {path}")
            else:
                seen_dirs.setdefault(real_path, label)
            if os.path.exists(path) and not os.path.isdir(path):
                problems.append(f"{label}已存在同名文件，无法创建目录: {path}")
        else:
            previous_label = seen_files.get(real_path) or seen_dirs.get(real_path)
            if previous_label is None and file_id is not None:
                previous_label = seen_output_ids.get(file_id)
            if previous_label is not None:
                problems.append(f"{label}与{previous_label}指向同一路径: {path}")
            else:
                seen_files[real_path] = label
                if file_id is not None:
                    seen_output_ids[file_id] = label
            if os.path.isdir(path):
                problems.append(f"{label}指向已存在的目录，无法写入文件: {path}")
        if not os.path.exists(path):
            ancestor = _nearest_existing_ancestor(path)
            if ancestor is not None and not os.path.isdir(ancestor):
                problems.append(
                    f"{label}的父路径是已存在的文件，无法在其下创建输出: {path}（父路径 {ancestor}）"
                )
    return problems

def write_manifest(
    records: List["AttachmentRecord"],
    manifest_path: Optional[str]
) -> Optional[str]:
    """
    将导出的图/表信息写入 CSV 清单。

    Args:
        records: 图/表提取记录列表
        manifest_path: 清单输出路径（为 None 则不输出）

    Returns:
        写入的文件路径，如果未写入则返回 None
    """
    if not manifest_path:
        return None

    base_dir = os.path.dirname(os.path.abspath(manifest_path))
    if base_dir:
        os.makedirs(base_dir, exist_ok=True)

    with open(manifest_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        # 统一为 (type, id, page, caption, file, continued)
        w.writerow(["type", "id", "page", "caption", "file", "continued"])
        for r in records:
            rel = _relative_output_path(r.out_path, base_dir)
            w.writerow([r.kind, r.ident, r.page, r.caption, rel, int(r.continued)])

    logger.info(f"Wrote manifest: {manifest_path} (items={len(records)})")
    return manifest_path


# ============================================================================
# index.json 读写
# ============================================================================

def load_index_json_items(index_json_path: str) -> List[Dict[str, Any]]:
    """
    兼容层：从 index.json 中加载 items 列表，同时支持旧格式（list）和新格式（dict）。

    旧格式: [{"type": ..., "id": ..., "file": ...}, ...]
    新格式: {"version": "2.0", "items": [...], "figures": [...], "tables": [...], ...}

    Args:
        index_json_path: index.json 文件路径

    Returns:
        items 列表
    """
    with open(index_json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, list):
        # 旧格式：直接是 items 列表
        return data
    elif isinstance(data, dict):
        # 新格式：从 "items" 字段获取，或合并 "figures" + "tables"
        if "items" in data:
            return data["items"]
        else:
            # 兜底：合并 figures 和 tables
            figures = data.get("figures", [])
            tables = data.get("tables", [])
            return figures + tables
    else:
        return []


def snapshot_prunable_images(out_dir: str) -> Dict[str, Tuple[int, int, int, int]]:
    """记录运行前图片身份；不清理本轮新增或已被改写的文件。"""
    result = {}
    if not os.path.isdir(out_dir):
        return result
    for name in os.listdir(out_dir):
        if not name.endswith(".png") or not name.startswith(("Figure_", "Table_")):
            continue
        path = os.path.abspath(os.path.join(out_dir, name))
        try:
            st = os.stat(path, follow_symlinks=False)
            result[path] = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        except OSError:
            continue
    return result


def _pdf_content_hash16(pdf_path: str) -> Optional[str]:
    """与 write_index_json 一致的短内容哈希（sha256 前 16 位）。"""
    try:
        hasher = hashlib.sha256()
        with open(pdf_path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                hasher.update(chunk)
        return hasher.hexdigest()[:16]
    except OSError:
        return None


def load_owned_prunable_images(index_json_path: str, pdf_path: str) -> Set[str]:
    """读取「覆盖前」index.json 中属于当前 PDF 的图片绝对路径。

    共用资源目录时，目录里会残留其他文档的 Figure_*/Table_* PNG。
    仅当现有 index 确属当前 PDF（文件名 + 内容哈希一致）时，才把其中引用的
    图片视为本轮可清理的陈旧产物；同名不同内容或缺少哈希时返回空集，
    禁止误删他文档资源。
    """
    if not index_json_path or not pdf_path or not os.path.isfile(index_json_path):
        return set()
    try:
        with open(index_json_path, encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            return set()
        meta = data.get("meta")
        if not isinstance(meta, dict):
            return set()
        if meta.get("pdf") != os.path.basename(pdf_path):
            return set()
        indexed_hash = meta.get("pdf_hash")
        if not isinstance(indexed_hash, str) or not indexed_hash.startswith("sha256:"):
            return set()
        expected = indexed_hash.removeprefix("sha256:")
        actual = _pdf_content_hash16(pdf_path)
        if actual is None or actual != expected:
            return set()
        base_dir = os.path.dirname(os.path.abspath(index_json_path))
        owned: Set[str] = set()
        for item in load_index_json_items(index_json_path):
            rel = (item.get("file") or "").replace("\\", "/")
            if rel:
                owned.add(os.path.abspath(os.path.join(base_dir, rel)))
        return owned
    except Exception:
        return set()


def prune_unindexed_images(*, out_dir: str, index_json_path: str,
                           preexisting: Optional[Dict[str, Tuple[int, int, int, int]]] = None,
                           owned: Optional[Set[str]] = None) -> int:
    """
    只删除运行前已存在、身份未变且未被 index.json 引用的 Figure_*/Table_* PNG。
    无运行前快照时不执行删除；无效索引也不触发清理。

    Args:
        out_dir: 图片输出目录
        index_json_path: index.json 文件路径
        preexisting: 运行前图片身份快照
        owned: 本 PDF 上一轮 index 声明拥有的图片绝对路径集合。传入时（含空集）
            只清理该集合内的陈旧文件，避免共用目录误删他文档图片；
            为 None 时保持旧行为（凡快照内未引用者均可删，仅用于单测）。

    Returns:
        删除的文件数量
    """
    if not preexisting:
        return 0
    try:
        with open(index_json_path, encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            return 0
        base_dir = os.path.dirname(os.path.abspath(index_json_path))
        items = load_index_json_items(index_json_path)
        referenced_abs: set[str] = set()

        for it in items:
            rel = (it.get("file") or "").replace("\\", "/")
            if not rel:
                continue
            referenced_abs.add(os.path.abspath(os.path.join(base_dir, rel)))

        removed = 0
        for name in os.listdir(out_dir):
            if not name.lower().endswith(".png"):
                continue
            if not (name.startswith("Figure_") or name.startswith("Table_")):
                continue
            abs_path = os.path.abspath(os.path.join(out_dir, name))
            if abs_path in referenced_abs or abs_path not in preexisting:
                continue
            if owned is not None and abs_path not in owned:
                continue
            try:
                st = os.stat(abs_path, follow_symlinks=False)
                if (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns) != preexisting[abs_path]:
                    continue
                os.remove(abs_path)
                removed += 1
            except Exception as e:
                logger.warning(
                    f"Failed to remove file during prune: {abs_path}: {e}",
                    extra={'stage': 'prune_images'}
                )
        return removed
    except Exception as e:
        logger.warning(f"Prune failed: {e}", extra={'stage': 'prune_images'})
        return 0


# ============================================================================
# 文件名碰撞处理
# ============================================================================

def get_unique_path(base_path: str, *, reserved: Optional[Set[str]] = None) -> Tuple[str, bool]:
    """
    检查文件路径是否存在，如果存在则追加后缀 _1, _2, ... 直到找到唯一路径。

    Args:
        base_path: 基础文件路径
        reserved: 本轮已规划、尚未落盘的目标路径

    Returns:
        (unique_path, had_collision) 元组：
        - unique_path: 唯一的文件路径
        - had_collision: 是否发生了碰撞
    """
    reserved_abs = {os.path.abspath(path) for path in (reserved or ())}
    if not os.path.lexists(base_path) and os.path.abspath(base_path) not in reserved_abs:
        return base_path, False

    stem, ext = os.path.splitext(base_path)
    counter = 1
    while (
        os.path.lexists(f"{stem}_{counter}{ext}")
        or os.path.abspath(f"{stem}_{counter}{ext}") in reserved_abs
    ):
        counter += 1
    unique_path = f"{stem}_{counter}{ext}"
    logger.warning(
        "Filename collision detected: %s -> %s",
        os.path.basename(base_path),
        os.path.basename(unique_path),
    )
    return unique_path, True


# ============================================================================
# 扩展版 index.json 写入（P1-06）
# ============================================================================

# 全局运行 ID（用于关联日志和输出）
_RUN_ID: Optional[str] = None


@contextmanager
def staged_output_path(path: str) -> Iterator[str]:
    """在正式目标的同一目录暂存，保留相对路径基准与输出权限。"""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    temporary = os.path.join(parent, f".{os.path.basename(path)}-{uuid4().hex}")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        os.close(fd)
        if os.path.exists(path):
            shutil.copymode(path, temporary)
        yield temporary
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning("清理暂存文件失败: %s (%s)", temporary, exc)


def publish_extraction_files(
    replacements: List[Tuple[str, str]],
    new_files: List[Tuple[str, str]],
) -> None:
    """安装一轮产物；索引排在最后，失败时还原已安装的正式路径。"""
    backups: Dict[str, str] = {}
    installed: List[str] = []
    try:
        # 开始替换任何旧文件前保存所有备份；备份与目标同卷。
        for staged, target in replacements:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if os.path.exists(target):
                fd, backup = tempfile.mkstemp(prefix=".pdf-assets-backup-", dir=os.path.dirname(target))
                os.close(fd)
                backups[target] = backup
                shutil.copy2(target, backup)
                shutil.copymode(target, staged)

        for staged, target in new_files:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            # 独占预留防止并行进程或已有 Markdown 使用的 PNG 被覆盖。
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
            installed.append(target)
            os.close(fd)
            os.replace(staged, target)

        for staged, target in replacements:
            os.replace(staged, target)
            installed.append(target)
    except BaseException:
        for target in reversed(installed):
            try:
                backup = backups.get(target)
                if backup is None:
                    os.unlink(target)
                else:
                    os.replace(backup, target)
            except OSError as exc:
                kept = backups.pop(target, None)
                logger.error("恢复输出失败: %s (%s), 备份: %s", target, exc, kept)
        raise
    finally:
        for backup in backups.values():
            try:
                os.unlink(backup)
            except FileNotFoundError:
                pass
            except OSError as exc:
                logger.warning("清理输出备份失败: %s (%s)", backup, exc)


def get_run_id() -> str:
    """获取当前运行的唯一 ID（带毫秒，避免同一秒内两次运行互相覆盖产物）"""
    global _RUN_ID
    if _RUN_ID is None:
        _RUN_ID = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    return _RUN_ID


def set_run_id(run_id: str) -> None:
    """设置运行 ID（用于测试或外部指定）"""
    global _RUN_ID
    _RUN_ID = run_id


def write_index_json(
    records: List["AttachmentRecord"],
    index_path: str,
    *,
    # P1-06: 可选的元数据参数
    pdf_path: Optional[str] = None,
    preset: Optional[str] = None,
    # QA-04/QA-05: 运行追踪与重命名映射
    run_id: Optional[str] = None,
    log_jsonl: Optional[str] = None,
    layout_model: Optional["DocumentLayoutModel"] = None,
    validation: Optional["PDFValidationResult"] = None,
    qc_issues: Optional[List["QualityIssue"]] = None,
    extractor_version: str = "2.0.0",
    inventory: Optional[Dict[str, Any]] = None,
    text_file: Optional[str] = None,
    text_sha256: Optional[str] = None,
    expected_pdf_hash16: Optional[str] = None,
) -> Optional[str]:
    """
    写入扩展版 index.json，包含元数据便于复现和诊断。

    P1-06: 新增字段
    - version: index 格式版本
    - meta: PDF 信息、提取时间、版本、preset 等
    - layout: 版式信息（如果启用了 layout-driven）
    - quality_issues: 质量检查结果
    - figures/tables: 分开的图表列表

    Args:
        records: 图/表提取记录列表
        index_path: index.json 输出路径
        pdf_path: 源 PDF 文件路径
        preset: 使用的预设名称
        run_id: 运行 ID
        log_jsonl: 结构化日志文件路径
        layout_model: 版式模型
        validation: PDF 验证结果
        qc_issues: 质量问题列表
        extractor_version: 提取器版本
        text_file: 本轮成功写出的纯文本路径
        text_sha256: 本轮纯文本 UTF-8 内容的完整 SHA-256 十六进制值
        expected_pdf_hash16: 抽取前的 PDF 短哈希，写索引时源文件须保持一致

    Returns:
        写入的文件路径
    """
    base_dir = os.path.dirname(os.path.abspath(index_path))
    os.makedirs(base_dir, exist_ok=True)

    pdf_hash16 = _pdf_content_hash16(pdf_path) if pdf_path else None
    if expected_pdf_hash16 is not None and pdf_hash16 != expected_pdf_hash16:
        raise OSError(f"提取期间源 PDF 已变更或无法读取，索引未写入: {pdf_path}")

    pdf_hash = f"sha256:{pdf_hash16}" if pdf_hash16 else ""
    pdf_pages = 0
    if pdf_path and os.path.exists(pdf_path):
        try:
            if pdf_hash16 is None:
                raise OSError(f"无法读取源 PDF: {pdf_path}")
            # 延迟导入以避免循环依赖
            from .pdf_backend import open_pdf
            with open_pdf(pdf_path) as doc:
                pdf_pages = len(doc)
        except Exception as e:
            logger.warning(
                f"Failed to compute PDF hash/pages: {e}",
                extra={'stage': 'write_index_json'}
            )

    # 构建记录列表
    figures_list: List[Dict[str, Any]] = []
    tables_list: List[Dict[str, Any]] = []

    # BUG-245：跨页续表的 occurrence 必须写进正式索引。评测器把索引当预测，
    # 缺 occurrence 时默认 1；标注转换对跨页同 (kind, ident) 按页序递增，
    # 两页都框对也会被配对成 50%。口径与 tests/eval/convert_labelme_to_gt.py
    # 一致：同 kind+ident 按页码（再按原始顺序）从 1 递增。
    occurrence_by_record: Dict[int, int] = {}
    seen_occurrence: Dict[Tuple[str, str], int] = {}
    for r in sorted(
        records,
        key=lambda item: (str(item.kind), str(item.ident), int(item.page or 0)),
    ):
        key = (str(r.kind), str(r.ident))
        seen_occurrence[key] = seen_occurrence.get(key, 0) + 1
        occurrence_by_record[id(r)] = seen_occurrence[key]

    for r in records:
        rel = _relative_output_path(r.out_path, base_dir)
        entry = {
            "type": r.kind,
            "id": r.ident,
            "page": r.page,
            "occurrence": occurrence_by_record.get(id(r), 1),
            "caption": r.caption,
            "file": rel,
            # QA-05: 记录重命名映射（首次提取时 original == current == file）
            "original_file": rel,
            "current_file": rel,
            "continued": bool(r.continued),
            # A0-1: 验收数据模型扩展字段（坐标 round 到 1 位小数，与 layout 序列化风格一致）
            "final_bbox": [round(v, 1) for v in r.final_bbox] if r.final_bbox is not None else None,
            "caption_bbox": (
                [round(v, 1) for v in r.caption_bbox] if getattr(r, "caption_bbox", None) is not None else None
            ),
            "content_bboxes": [[round(v, 1) for v in bbox] for bbox in r.content_bboxes],
            "source_signals": list(r.source_signals),
            "pairing_confidence": r.pairing_confidence,
            "boundary_confidence": r.boundary_confidence,
            "warnings": list(r.warnings),
            "review_required": bool(r.review_required),
            "status": r.status,
        }
        if getattr(r, "debug_artifacts", None):
            entry["debug_artifacts"] = list(r.debug_artifacts)
        if r.kind == 'figure':
            figures_list.append(entry)
        else:
            tables_list.append(entry)

    # 构建输出结构
    output: Dict[str, Any] = {
        "version": "2.0",
        "meta": {
            "pdf": os.path.basename(pdf_path) if pdf_path else "",
            "pdf_hash": pdf_hash,
            "text_file": os.path.basename(text_file) if text_file else "",
            "pages": pdf_pages,
            "extracted_at": datetime.now().isoformat(),
            "extractor_version": extractor_version,
            "preset": preset or "custom",
            # QA-04: 运行追踪信息
            "run_id": run_id or get_run_id(),
            "run_log_jsonl": (
                os.path.relpath(os.path.abspath(log_jsonl), base_dir).replace("\\", "/")
                if log_jsonl else ""
            ),
        },
        "figures": figures_list,
        "tables": tables_list,
    }

    if text_sha256 is not None:
        output["meta"]["text_sha256"] = text_sha256

    # 添加版式信息（如果有）
    if layout_model is not None:
        output["layout"] = {
            "columns": layout_model.num_columns,
            "typical_line_height": round(layout_model.typical_line_height, 2),
            "typical_font_size": round(layout_model.typical_font_size, 2),
            "page_size": [round(layout_model.page_size[0], 1), round(layout_model.page_size[1], 1)],
        }

    # 添加验证信息（如果有）
    if validation is not None:
        output["validation"] = {
            "is_valid": validation.is_valid,
            "has_text_layer": validation.has_text_layer,
            "text_layer_ratio": round(validation.text_layer_ratio, 2),
            "warnings": validation.warnings,
        }

    # 添加质量问题（如果有）
    if qc_issues:
        output["quality_issues"] = [
            {
                "level": issue.level,
                "category": issue.category,
                "message": issue.message,
            }
            for issue in qc_issues
        ]

    # 兼容性：保留 items 字段（旧版格式）
    all_items = figures_list + tables_list
    output["items"] = all_items
    if inventory:
        output["inventory"] = inventory

    with open(index_path, 'w', encoding='utf-8') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    logger.info(f"Wrote index: {index_path} (figures={len(figures_list)}, tables={len(tables_list)})")
    return index_path


# ============================================================================
# 便捷导出（向后兼容）
# ============================================================================

# 向后兼容的别名
_load_index_json_items = load_index_json_items
