# -*- coding: utf-8 -*-
"""BUG-245：正式旧索引缺少 occurrence 时，评测按页序恢复跨页续表编号。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import fitz
import pytest

EVAL_DIR = Path(__file__).resolve().parents[1] / "eval"
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

from run_eval import load_preds, main  # noqa: E402


_BOX = [10, 20, 110, 70]


def _write_case_images(folder: Path, items: list[dict]) -> None:
    folder.mkdir(parents=True)
    with fitz.open() as doc:
        page = doc.new_page()
        page.draw_rect(fitz.Rect(_BOX), fill=(0.4, 0.5, 0.6))
        image = page.get_pixmap(clip=fitz.Rect(_BOX)).tobytes("png")
        for item in items:
            (folder / item["file"]).write_bytes(image)


def test_legacy_formal_index_pairs_continued_tables_correctly(tmp_path, capsys) -> None:
    pred_root = tmp_path / "predictions"
    index = pred_root / "demo" / "images" / "index.json"
    items = [
        {"type": "table", "id": "S 1", "page": 2, "file": "p2.png", "continued": True,
         "final_bbox": _BOX},
        {"type": "table", "id": "S1", "page": 1, "file": "p1.png", "continued": False,
         "final_bbox": _BOX},
    ]
    _write_case_images(index.parent, items)
    original = json.dumps({"version": "2.0", "items": items})
    index.write_text(original, encoding="utf-8")

    gt_dir = tmp_path / "gt"
    gt = gt_dir / "demo" / "gt.json"
    gt.parent.mkdir(parents=True)
    gt.write_text(json.dumps({"document_id": "demo", "assets": [
        {"kind": "table", "ident": "S1", "caption_page": page, "occurrence": page,
         "group_id": "g-table-S1", "content_bboxes": [_BOX],
         "elements": [{"name": "content", "bbox": _BOX}]}
        for page in (1, 2)
    ]}), encoding="utf-8")

    assert main(["--gt-dir", str(gt_dir), "--pred-root", str(pred_root)]) == 0
    report = json.loads(capsys.readouterr().out)
    metrics = report["metrics"]
    assert metrics["count_alignment"]["n_pred_exported"] == 2
    assert metrics["pairing"]["pairing_accuracy"] == 1.0
    assert metrics["content_coverage"]["mean"] == 1.0
    assert index.read_text(encoding="utf-8") == original


def test_formal_index_preserves_explicit_numbers_and_stable_same_page_order(tmp_path) -> None:
    index = tmp_path / "index.json"
    items = [
        {"type": "table", "id": "S 1", "page": 2, "final_bbox": _BOX},
        {"kind": "table", "ident": "S1", "caption_page": 1, "occurrence": 1},
        {"type": "table", "id": "S1", "page": 2, "occurrence": None},
        {"type": "table", "id": "S1", "page": 3, "occurrence": 2},
        {"type": "figure", "id": "S1", "page": 4, "final_bbox": _BOX},
        {"type": "table", "id": "S2", "page": 4, "final_bbox": _BOX},
    ]
    index.write_text(json.dumps({"items": items}), encoding="utf-8")

    predictions = load_preds(index, "demo")

    assert [pred["occurrence"] for pred in predictions] == [3, 1, 4, 2, 1, 1]
    assert [pred["caption_page"] for pred in predictions] == [2, 1, 2, 3, 4, 4]
    assert [pred["key"] for pred in predictions[:4]] == [
        "demo|table|S1|p2|o3|g-", "demo|table|S1|p1|o1|g-",
        "demo|table|S1|p2|o4|g-", "demo|table|S1|p3|o2|g-",
    ]


@pytest.mark.parametrize("top_level_key", ["predictions", "attachments", None])
def test_experimental_predictions_keep_existing_occurrence_defaults(tmp_path, top_level_key) -> None:
    path = tmp_path / "predictions.json"
    items = [
        {"type": "table", "ident": "1", "page": 2, "final_bbox": _BOX},
        {"type": "table", "ident": "1", "page": 1, "occurrence": 4, "final_bbox": _BOX},
    ]
    payload = {top_level_key: items} if top_level_key else items
    path.write_text(json.dumps(payload), encoding="utf-8")

    assert [pred["occurrence"] for pred in load_preds(path, "demo")] == [1, 4]
