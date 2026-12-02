"""BUG-243：共享页眉和文件名不足以证明摘要文本与源 PDF 同源。"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import fitz
import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "skills" / "pdf-markdown-summary" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core import summarize_pdf  # noqa: E402


def _prepare_summary(directory: Path, body: str) -> tuple[Path, Path, Path]:
    directory.mkdir()
    pdf = directory / "paper.pdf"
    images = directory / "images"
    text = directory / "text" / "paper.txt"
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((60, 55), "Proceedings of the Example Conference on Document Analysis")
        page.insert_text((60, 120), body)
        page.draw_rect(fitz.Rect(75, 175, 455, 325), fill=(0.3, 0.4, 0.5))
        page.insert_text((70, 350), "Figure 1: Evaluation plot.")
        document.save(pdf)
    args = ["--pdf", str(pdf), "--out-dir", str(images), "--text-path", str(text)]
    assert summarize_pdf.main(args) == 0
    index = json.loads((images / "index.json").read_text(encoding="utf-8"))
    assert index["items"] and all((images / item["file"]).is_file() for item in index["items"])
    return pdf, images, text


@pytest.mark.parametrize("legacy_index", [False, True])
def test_summary_reuse_checks_whole_text_despite_shared_header_and_basename(
    tmp_path: Path, legacy_index: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    source, images, source_text = _prepare_summary(
        tmp_path / "source", "The source paper studies automated crop boundaries."
    )
    _, _, foreign_text = _prepare_summary(
        tmp_path / "foreign", "The foreign paper investigates agricultural irrigation."
    )
    assert source_text.name == foreign_text.name
    assert source_text.read_text(encoding="utf-8").splitlines()[0] == foreign_text.read_text(encoding="utf-8").splitlines()[0]
    index_path = images / "index.json"
    if legacy_index:
        index = json.loads(index_path.read_text(encoding="utf-8"))
        index["meta"].pop("text_sha256", None)
        index["meta"].pop("text_file", None)
        index_path.write_text(json.dumps(index), encoding="utf-8")

    args = ["--pdf", str(source), "--out-dir", str(images), "--reuse-existing"]
    assert summarize_pdf.main([*args, "--text-path", str(source_text)]) == 0
    portable_text = source_text.read_text(encoding="utf-8").replace("\n", "\r\n")
    if legacy_index:
        portable_text = "\x00" + portable_text
    source_text.write_bytes(portable_text.encode("utf-8"))
    assert summarize_pdf.main([*args, "--text-path", str(source_text)]) == 0
    capsys.readouterr()
    assert summarize_pdf.main([*args, "--text-path", str(foreign_text)]) == 1
    captured = capsys.readouterr()
    assert "与源 PDF 内容不一致" in captured.err
    assert "Summary assets prepared" not in captured.out


def test_summary_index_records_full_prepared_text_hash(tmp_path: Path) -> None:
    _, images, text = _prepare_summary(tmp_path / "source", "Text used to prepare a reading summary.")
    meta = json.loads((images / "index.json").read_text(encoding="utf-8"))["meta"]
    expected = hashlib.sha256(text.read_bytes()).hexdigest()
    assert meta["text_sha256"] == expected


def test_summary_preparation_fails_when_text_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from lib import text_extract

    pdf, images, text = _prepare_summary(tmp_path / "source", "Existing source text.")
    index_path = images / "index.json"
    previous_index = index_path.read_bytes()
    capsys.readouterr()

    def fail_open(path, mode="r", *args, **kwargs):
        if text.name in Path(path).name and mode == "wb":
            raise PermissionError("simulated write failure")
        return open(path, mode, *args, **kwargs)

    monkeypatch.setattr(text_extract, "open", fail_open, raising=False)
    args = ["--pdf", str(pdf), "--out-dir", str(images), "--text-path", str(text)]
    assert summarize_pdf.main(args) != 0
    assert "Summary assets prepared" not in capsys.readouterr().out
    assert index_path.read_bytes() == previous_index


def test_summary_preparation_does_not_publish_an_index_when_source_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from lib import text_extract

    pdf, images, text = _prepare_summary(tmp_path / "source", "Text from the initial PDF.")
    replacement, _, _ = _prepare_summary(tmp_path / "other", "Text from the later PDF.")
    index_path = images / "index.json"
    previous_index = index_path.read_bytes()
    capsys.readouterr()

    write_text = text_extract.write_extracted_plain_text

    def replace_source_after_writing_text(pdf_path, out_text):
        digest = write_text(pdf_path, out_text)
        assert digest is not None
        replacement.replace(pdf)
        return digest

    monkeypatch.setattr(text_extract, "write_extracted_plain_text", replace_source_after_writing_text)
    args = ["--pdf", str(pdf), "--out-dir", str(images), "--text-path", str(text)]
    assert summarize_pdf.main(args) != 0
    assert "Summary assets prepared" not in capsys.readouterr().out
    assert index_path.read_bytes() == previous_index
