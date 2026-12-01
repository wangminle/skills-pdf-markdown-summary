# -*- coding: utf-8 -*-
"""V0.6.15 业务复审（CHK-101）缺陷回归：BUG-237～247。

BUG-237 旋转页的公式截图为纯白：公式 bbox 来自旋转归一化后的文本层，截图却用保留
/Rotate 的页面去裁。现在公式截图与精修重渲染都经 open_pdf 打开；截不出墨迹时退回文本合并。

BUG-238 按页解析缓存返回旧正文：文件身份只看路径、大小与修改时间，页面状态只看内容流
对象号。等大小等修改时间的替换文件、原地改写的内容流都命中旧结果。现在文件身份加设备号、
inode 与变更时间，页面状态加内容流原始字节的摘要。

BUG-239 双栏到文档后部才出现：版式模型只采样最前面 5 页，正文收集又被「满宽页远多于
候选页」否决。现在版式模型采样提供栏位证据的页，正文收集只在没有任何逐页证据成立时才否决。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import fitz
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = PROJECT_ROOT / "skills" / "pdf-markdown-summary" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import core.pdf_to_markdown as markdown_entry  # noqa: E402 - local script path is set above
import lib.pdf_backend as pdf_backend  # noqa: E402
from lib.pdf_backend import open_pdf  # noqa: E402


# ---------------------------------------------------------------------------
# BUG-237：旋转页公式截图
# ---------------------------------------------------------------------------

def _make_equation_pdf(path: Path, rotation: int = 0) -> Path:
    """一页三行公式，上下各一句正文；rotation 是页面的 /Rotate 角度。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with fitz.open() as doc:
        page = doc.new_page(width=620, height=800)
        for x, y, text in [
            (40, 35, "We compute an agreement metric for this evaluation."),
            (150, 140, "P(A) - P(E)"), (150, 158, "K--"), (160, 176, "1 - P(E)"),
            (40, 250, "Higher values indicate better annotation quality."),
        ]:
            page.insert_text((x, y), text, fontsize=10)
        page.set_rotation(rotation)
        doc.save(path)
    return path


def _ink_channels(png: Path) -> int:
    return sum(channel < 240 for channel in fitz.Pixmap(str(png)).samples)


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_equation_screenshot_on_rotated_page_matches_upright_page(tmp_path: Path, rotation: int) -> None:
    """修复前：90°/180°/270° 的截图有墨迹像素为 0，却以 ready 状态替换了公式原文。"""
    reference, rotated = tmp_path / "upright", tmp_path / f"rotated-{rotation}"
    for folder, angle in ((reference, 0), (rotated, rotation)):
        pdf = _make_equation_pdf(folder / "formula.pdf", angle)
        assert markdown_entry.main([
            "--pdf", str(pdf), "--out", str(folder / "paper.md"), "--images", "figures", "--tables", "off",
        ]) == 0
        report = json.loads((folder / "text" / "conversion_report.json").read_text(encoding="utf-8"))
        assert report["equations"]["screenshot"] == 1

    upright_png = next(reference.glob("images/Equation_*.png"))
    rotated_png = next(rotated.glob("images/Equation_*.png"))

    # 页面旋转在打开时归一化：同一页无论 /Rotate 是多少，截图逐像素相同
    assert _ink_channels(rotated_png) > 0
    assert fitz.Pixmap(str(rotated_png)).samples == fitz.Pixmap(str(upright_png)).samples


def test_pixmap_has_no_ink_tells_blank_from_drawn() -> None:
    white = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 8, 6), False)
    white.clear_with(255)
    drawn = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 8, 6), False)
    drawn.clear_with(255)
    drawn.set_pixel(3, 2, (0, 0, 0))

    assert markdown_entry._pixmap_has_no_ink(white)
    assert not markdown_entry._pixmap_has_no_ink(drawn)


def test_equation_screenshot_without_ink_falls_back_to_text(tmp_path: Path, monkeypatch) -> None:
    """截不到墨迹时不能交付一张白图：退回文本合并，并记一次渲染回退。"""
    pdf = _make_equation_pdf(tmp_path / "formula.pdf")
    monkeypatch.setattr(markdown_entry, "_pixmap_has_no_ink", lambda pix: True)

    assert markdown_entry.main([
        "--pdf", str(pdf), "--out", str(tmp_path / "paper.md"), "--images", "figures", "--tables", "off",
    ]) == 0

    report = json.loads((tmp_path / "text" / "conversion_report.json").read_text(encoding="utf-8"))
    assert (report["equations"]["screenshot"], report["equations"]["text_merged"]) == (0, 1)
    assert report["equations"]["render_fallback"] == 1
    assert "```text\nP(A) - P(E)" in (tmp_path / "paper.md").read_text(encoding="utf-8")
    assert not list(tmp_path.glob("images/Equation_*.png"))


def test_refinement_rerender_crops_rotated_page_in_normalised_coordinates(tmp_path: Path) -> None:
    """精修后的重渲染同理：新 bbox 在归一化坐标系里，旋转页上不能裁到空白处。"""
    from lib.pipeline import _rerender_asset

    pdf = tmp_path / "rotated.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=620, height=800)
        page.draw_rect(fitz.Rect(150, 140, 200, 180), color=(0, 0, 0), fill=(0, 0, 0))
        page.set_rotation(90)
        doc.save(pdf)
    out = tmp_path / "rerendered.png"

    assert _rerender_asset(str(pdf), 0, [150, 140, 200, 180], str(out), dpi=72) is True

    pixmap = fitz.Pixmap(str(out))
    assert (pixmap.width, pixmap.height) == (50, 40)
    assert sum(pixmap.samples) < 50 * 40 * 3 * 16   # 几乎全是黑


# ---------------------------------------------------------------------------
# BUG-238：按页解析缓存的文件身份与页面状态
# ---------------------------------------------------------------------------

OLD_TEXT = "Old first document paragraph with equal size."
NEW_TEXT = "New first document paragraph with equal size."
NO_ASSETS = ["--images", "off", "--tables", "off"]


def _make_text_pdf(path: Path, text: str) -> Path:
    """两段等长文字生成的 PDF 大小相同；no_new_id 让两次保存的其余字节也一致。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with fitz.open() as doc:
        doc.new_page().insert_text((60, 100), text)
        doc.save(path, no_new_id=True)
    return path


def _replace_with_equal_size_equal_mtime_file(target: Path, replacement: Path) -> None:
    old_stat = target.stat()
    assert target.stat().st_size == replacement.stat().st_size
    os.utime(replacement, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    os.replace(replacement, target)
    new_stat = target.stat()
    assert new_stat.st_size == old_stat.st_size and new_stat.st_mtime_ns == old_stat.st_mtime_ns
    assert new_stat.st_ino != old_stat.st_ino


def test_replaced_pdf_with_same_size_and_mtime_yields_new_body_text(tmp_path: Path) -> None:
    """修复前：同一进程里第二次转换仍输出旧正文，并标 ready。"""
    target = _make_text_pdf(tmp_path / "sample.pdf", OLD_TEXT)
    replacement = _make_text_pdf(tmp_path / "other.pdf", NEW_TEXT)

    assert markdown_entry.main(["--pdf", str(target), "--out", str(tmp_path / "old.md"), *NO_ASSETS]) == 0
    _replace_with_equal_size_equal_mtime_file(target, replacement)
    assert markdown_entry.main(["--pdf", str(target), "--out", str(tmp_path / "new.md"), *NO_ASSETS]) == 0

    assert OLD_TEXT in (tmp_path / "old.md").read_text(encoding="utf-8")
    assert NEW_TEXT in (tmp_path / "new.md").read_text(encoding="utf-8")


def test_overwritten_pdf_in_same_inode_with_restored_mtime_yields_new_body_text(tmp_path: Path) -> None:
    """不换 inode、只把新内容写进同一个文件并把修改时间改回去，也不能沿用旧解析。"""
    target = _make_text_pdf(tmp_path / "sample.pdf", OLD_TEXT)
    replacement = _make_text_pdf(tmp_path / "other.pdf", NEW_TEXT)

    with open_pdf(str(target)) as doc:
        assert doc[0].get_text("text").strip() == OLD_TEXT
    old_stat = target.stat()
    target.write_bytes(replacement.read_bytes())
    os.utime(target, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    assert target.stat().st_ino == old_stat.st_ino and target.stat().st_size == old_stat.st_size

    with open_pdf(str(target)) as doc:
        assert doc[0].get_text("text").strip() == NEW_TEXT


def test_in_place_stream_update_in_open_document_yields_new_text(tmp_path: Path) -> None:
    """已打开的文档里原地改写内容流：对象号、页面框都没变，只有字节变了。"""
    target = _make_text_pdf(tmp_path / "mutable.pdf", OLD_TEXT)

    with open_pdf(str(target)) as doc:
        page = doc[0]
        assert page.get_text("text").strip() == OLD_TEXT
        assert page.get_text("dict")["blocks"]      # 结构化解析也已进缓存
        (xref,) = page.raw.get_contents()
        stream = doc.raw.xref_stream(xref)
        old_hex, new_hex = OLD_TEXT.encode().hex().encode(), NEW_TEXT.encode().hex().encode()
        assert old_hex in stream
        doc.raw.update_stream(xref, stream.replace(old_hex, new_hex))

        assert doc[0].raw.get_contents() == [xref]
        assert doc[0].get_text("text").strip() == NEW_TEXT
        assert NEW_TEXT in json.dumps(doc[0].get_text("dict"))


def test_unchanged_pdf_still_hits_the_parse_cache(tmp_path: Path) -> None:
    """身份变严不能把缓存废掉：文件没动过时，第二次打开全部命中。"""
    target = _make_text_pdf(tmp_path / "stable.pdf", OLD_TEXT)
    with open_pdf(str(target)) as doc:
        doc[0].get_text("dict")
        doc[0].get_text("text")
        doc[0].get_drawings()
    warmed = pdf_backend.parse_cache_stats()
    assert warmed["entries"] >= 2

    with open_pdf(str(target)) as doc:
        doc[0].get_text("text")
        doc[0].get_drawings()

    stats = pdf_backend.parse_cache_stats()
    assert stats["hits"] - warmed["hits"] == 2      # 纯文本与矢量图都直接命中
    assert stats["misses"] == warmed["misses"]      # 没有因为身份变严而重新解析


# ---------------------------------------------------------------------------
# BUG-239：正文到后面才分栏
# ---------------------------------------------------------------------------

def _make_pdf_with_late_two_column_page(path: Path, prefix_pages: int) -> Path:
    """前面 prefix_pages 页是通栏的引言，最后一页才是左右两栏正文。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with fitz.open() as doc:
        for index in range(prefix_pages):
            page = doc.new_page(width=600, height=800)
            for row in range(8):
                page.insert_text(
                    (42, 120 + row * 25),
                    f"Preface P{index:02} R{row:02} is full width and deliberately uses a long single column of prose.",
                    fontname="cour", fontsize=10,
                )
        page = doc.new_page(width=600, height=800)
        # 同一基线上的两栏文字各自画在独立文档上再叠加，否则会并成一个整行块
        with fitz.open() as left, fitz.open() as right:
            for column, x, label in ((left, 42, "LEFT"), (right, 315, "RIGHT")):
                overlay = column.new_page(width=600, height=800)
                for row in range(6):
                    overlay.insert_text((x, 120 + row * 26), f"{label} R{row:02} distinct column prose for the test.",
                                        fontsize=10, fontname="cour")
                page.show_pdf_page(page.rect, column, 0)
        doc.save(path)
    return path


def _convert_text_only(pdf: Path, out: Path) -> tuple:
    assert markdown_entry.main([
        "--pdf", str(pdf), "--out", str(out / "paper.md"), "--images", "off", "--tables", "off",
        "--layout-model-detail", "summary",
    ]) == 0
    blocks = json.loads((out / "text" / "markdown_blocks.json").read_text(encoding="utf-8"))
    layout = json.loads((out / "images" / "layout_model.json").read_text(encoding="utf-8"))
    return blocks, layout


@pytest.mark.parametrize("prefix_pages", [5, 8])
def test_late_two_column_page_is_detected_by_both_layers(tmp_path: Path, prefix_pages: int) -> None:
    """修复前：前置 5 页时正文判 2 栏、版式模型判 1 栏；前置 8 页时两层都判 1 栏，末页左右行交错。"""
    pdf = _make_pdf_with_late_two_column_page(tmp_path / "input.pdf", prefix_pages)

    blocks, layout = _convert_text_only(pdf, tmp_path / "out")

    assert blocks["meta"]["num_columns"] == 2
    assert layout["num_columns"] == 2
    last_page = [block["text"] for block in blocks["blocks"] if block["page"] == prefix_pages + 1 and block["text"]]
    assert last_page == (
        [f"LEFT R{row:02} distinct column prose for the test." for row in range(6)]
        + [f"RIGHT R{row:02} distinct column prose for the test." for row in range(6)]
    )
    # 前面的单栏页保持原来的页内顺序
    preface = [block["text"] for block in blocks["blocks"] if block["page"] == 1 and block["text"]]
    assert preface == [f"Preface P00 R{row:02} is full width and deliberately uses a long single column of prose."
                       for row in range(8)]


def test_single_column_pages_in_mixed_document_are_not_reordered(tmp_path: Path) -> None:
    """分栏页在后面时，不能把前面通栏页的行按栏重排，也不能把它们标成左栏或右栏。"""
    from lib import text_extract

    pdf = _make_pdf_with_late_two_column_page(tmp_path / "input.pdf", 2)

    gathered = text_extract.gather_structured_text(str(pdf))

    assert gathered.num_columns == 2
    assert all(paragraph.column == -1 for paragraph in gathered.paragraphs if paragraph.page <= 2)
    assert {paragraph.column for paragraph in gathered.paragraphs if paragraph.page == 3} == {0, 1}



def test_equation_batch_reuses_one_pdf_document(tmp_path: Path, monkeypatch) -> None:
    """同一批多个公式只打开一次 PDF，旋转归一化语义保持不变。"""
    import inspect

    from lib import pdf_backend

    pdf = tmp_path / "two-formulas.pdf"
    with fitz.open() as doc:
        for _ in range(2):
            page = doc.new_page(width=620, height=800)
            for x, y, text in [
                (40, 35, "We compute an agreement metric for this evaluation."),
                (150, 140, "P(A) - P(E)"), (150, 158, "K--"), (160, 176, "1 - P(E)"),
                (40, 250, "Higher values indicate better annotation quality."),
            ]:
                page.insert_text((x, y), text, fontsize=10)
        doc.save(pdf)

    real_open = pdf_backend.open_pdf
    calls = []

    def counted_open(path):
        frame = inspect.currentframe().f_back
        if frame is not None and frame.f_code.co_name == "_preserve_equation_regions":
            calls.append(path)
        return real_open(path)

    monkeypatch.setattr(pdf_backend, "open_pdf", counted_open)
    assert markdown_entry.main([
        "--pdf", str(pdf), "--out", str(tmp_path / "paper.md"),
        "--images", "figures", "--tables", "off",
    ]) == 0
    report = json.loads((tmp_path / "text" / "conversion_report.json").read_text(encoding="utf-8"))
    assert report["equations"]["screenshot"] == 2
    assert calls == [str(pdf)]


def test_rerender_reuses_caller_document_without_reopening(tmp_path: Path, monkeypatch) -> None:
    """Layout 精修循环传入外层文档后，不得再为单张资产打开新句柄。"""
    from lib import pdf_backend
    from lib.pipeline import _rerender_asset

    pdf = tmp_path / "source.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=100, height=100)
        page.draw_rect(fitz.Rect(10, 10, 40, 40), color=(0, 0, 0), fill=(0, 0, 0))
        doc.save(pdf)

    with pdf_backend.open_pdf(str(pdf)) as doc:
        monkeypatch.setattr(
            pdf_backend, "open_pdf",
            lambda _path: (_ for _ in ()).throw(AssertionError("不应重复打开 PDF")),
        )
        assert _rerender_asset(
            str(pdf), 0, [10, 10, 40, 40], str(tmp_path / "asset.png"),
            dpi=72, document=doc,
        ) is True
