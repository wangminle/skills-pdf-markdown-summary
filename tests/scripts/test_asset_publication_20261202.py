"""BUG-284：摘要产物发布失败必须保留上一轮可用文本、索引和图片。"""
from __future__ import annotations

import errno
import json
import os
import sys
from pathlib import Path

import fitz
import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "skills" / "pdf-markdown-summary" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core import summarize_pdf  # noqa: E402
from lib import output, text_extract  # noqa: E402


def _write_pdf(path: Path, topic: str, with_figure: bool = True) -> None:
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((60, 100), f"The article studies {topic} as the main research topic.")
        if with_figure:
            page.draw_rect(fitz.Rect(75, 175, 455, 325), fill=(0.3, 0.4, 0.5))
            page.insert_text((70, 350), f"Figure 1: Analysis of {topic}.")
        document.save(path)


@pytest.fixture
def prepared(tmp_path: Path) -> tuple[list[str], Path, Path, Path, dict[Path, bytes]]:
    pdf = tmp_path / "paper.pdf"
    images = tmp_path / "images"
    text = tmp_path / "text" / "paper.txt"
    index = images / "index.json"
    _write_pdf(pdf, "Astronomy")
    args = ["--pdf", str(pdf), "--out-dir", str(images), "--text-path", str(text)]
    assert summarize_pdf.main(args) == 0
    pngs = [images / item["file"] for item in json.loads(index.read_text())["items"]]
    assert pngs and all(path.is_file() for path in pngs)
    previous = {path: path.read_bytes() for path in [text, index, *pngs]}
    return args, pdf, text, index, previous


class _FailAfterFirstWrite:
    def __init__(self, handle):
        self.handle = handle

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.handle.close()

    def write(self, payload):
        self.handle.write(payload[:10])
        self.handle.flush()
        raise OSError(errno.ENOSPC, "injected partial write")


@pytest.mark.parametrize("failed_product", ["text", "index", "png"])
def test_failed_preparation_preserves_previous_bundle(
    prepared, monkeypatch: pytest.MonkeyPatch, failed_product: str
) -> None:
    args, _, text, index, previous = prepared

    def fail_open(path, mode="r", *flags, **kwargs):
        handle = open(path, mode, *flags, **kwargs)
        product = text if failed_product == "text" else index
        if "w" in mode and product.name in Path(path).name:
            return _FailAfterFirstWrite(handle)
        return handle

    def fail_png(*args, **kwargs):
        raise OSError(errno.ENOSPC, "injected PNG failure")

    with monkeypatch.context() as patch:
        if failed_product == "png":
            patch.setattr(output, "save_pixmap_clean", fail_png)
        else:
            module = text_extract if failed_product == "text" else output
            patch.setattr(module, "open", fail_open, raising=False)
        assert summarize_pdf.main(args) != 0

    assert {path: path.read_bytes() for path in previous} == previous
    assert set(index.parent.glob("*.png")) == {path for path in previous if path.suffix == ".png"}
    assert summarize_pdf.main([*args, "--reuse-existing"]) == 0


def test_source_change_rejection_keeps_previous_text(
    prepared, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    args, pdf, _, index, previous = prepared
    original = pdf.read_bytes()
    replacement = tmp_path / "replacement.pdf"
    _write_pdf(replacement, "Irrigation")
    write_text = text_extract.write_extracted_plain_text

    def switch_source_before_text(pdf_path, out_text):
        replacement.replace(pdf)
        return write_text(pdf_path, out_text)

    with monkeypatch.context() as patch:
        patch.setattr(text_extract, "write_extracted_plain_text", switch_source_before_text)
        assert summarize_pdf.main(args) != 0

    pdf.write_bytes(original)
    assert {path: path.read_bytes() for path in previous} == previous
    assert set(index.parent.glob("*.png")) == {path for path in previous if path.suffix == ".png"}
    assert summarize_pdf.main([*args, "--reuse-existing"]) == 0


def test_canonical_index_install_failure_restores_replaced_text(
    prepared, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    args, pdf, _, index, previous = prepared
    original = pdf.read_bytes()
    replacement = tmp_path / "replacement.pdf"
    _write_pdf(replacement, "Irrigation")
    replacement.replace(pdf)
    replace = os.replace

    def fail_index_install(src, dst, *flags, **kwargs):
        if Path(dst) == index:
            raise OSError(errno.ENOSPC, "injected index installation failure")
        return replace(src, dst, *flags, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(output.os, "replace", fail_index_install)
        assert summarize_pdf.main(args) != 0

    pdf.write_bytes(original)
    assert {path: path.read_bytes() for path in previous} == previous
    assert set(index.parent.glob("*.png")) == {path for path in previous if path.suffix == ".png"}
    assert summarize_pdf.main([*args, "--reuse-existing"]) == 0


def test_summary_reuse_rejects_index_items_without_filenames(prepared) -> None:
    args, _, _, index, _ = prepared
    payload = json.loads(index.read_text())
    for field in ("file", "current_file", "original_file"):
        payload["items"][0][field] = ""
    index.write_text(json.dumps(payload), encoding="utf-8")

    assert summarize_pdf.main([*args, "--reuse-existing"]) == 1


def test_summary_still_reuses_a_document_with_no_assets(tmp_path: Path) -> None:
    pdf = tmp_path / "paper.pdf"
    images = tmp_path / "images"
    text = tmp_path / "text" / "paper.txt"
    _write_pdf(pdf, "Astronomy", with_figure=False)
    args = ["--pdf", str(pdf), "--out-dir", str(images), "--text-path", str(text)]
    assert summarize_pdf.main(args) == 0
    assert json.loads((images / "index.json").read_text())["items"] == []
    assert summarize_pdf.main([*args, "--reuse-existing"]) == 0


def test_staged_output_preserves_file_permissions(tmp_path: Path) -> None:
    result = tmp_path / "paper.txt"
    reference = tmp_path / "reference.txt"
    reference.write_text("reference")
    with output.staged_output_path(str(result)) as staged:
        Path(staged).write_text("first publication")
        os.replace(staged, result)
    assert result.stat().st_mode == reference.stat().st_mode

    result.chmod(0o640)
    original_mode = result.stat().st_mode
    with output.staged_output_path(str(result)) as staged:
        Path(staged).write_text("second publication")
        os.replace(staged, result)
    assert result.stat().st_mode == original_mode
