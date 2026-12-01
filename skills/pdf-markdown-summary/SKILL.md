---
name: pdf-markdown-summary
description: Convert PDFs, especially research papers and technical reports, into structured Markdown with extracted figure/table screenshots, or prepare figure-aware reading summaries. Use for "PDF 转 Markdown", "转 md", "提取图表", "论文摘要", "带图摘要", "阅读笔记", "论文阅读摘要", "资料库入库", "处理这篇论文", "extract figures/tables from PDF", and "paper summary with figures". Do not use for generic PDF merge/split/rotate/watermark/encrypt/form-filling tasks; use the system pdf skill for those.
---

# PDF Markdown Summary

Use this skill to convert PDFs into Markdown, extract Figure/Table PNG assets, and prepare text-plus-image materials for paper reading summaries.

Current package version: **0.6.16**.

## Core Workflow

1. Choose the entry point:
   - `scripts/pdf_to_markdown.py` for PDF -> Markdown.
   - `scripts/summarize_pdf.py` for summary assets only.
   - `scripts/process_pdf.py` for Markdown plus summary assets in one run.
   - `scripts/extract_pdf_assets.py` only when tuning figure/table extraction.
2. Run the script with `--preset robust` unless a narrow diagnostic task requires custom flags.
3. Inspect generated Markdown, `images/index.json`, extracted PNGs, and any `--debug-visual` overlays when crop quality matters.
4. For summaries, read both `text/<paper>.txt` and the extracted images before writing the final note.

## Commands

```bash
python3 scripts/pdf_to_markdown.py --pdf "<paper>.pdf" --out "<paper>.md" --images figures --tables screenshot
```

```bash
python3 scripts/summarize_pdf.py --pdf "<paper>.pdf" --preset robust
```

```bash
python3 scripts/process_pdf.py --pdf "<paper>.pdf" --out "<paper>.md" --preset robust
```

For crop diagnostics:

```bash
python3 scripts/extract_pdf_assets.py --pdf "<paper>.pdf" --preset robust --debug-visual --debug-captions
```

Layout-backend (optional, experimental):

```bash
python3 scripts/extract_pdf_assets.py --pdf "<paper>.pdf" --preset robust --layout-backend pymupdf4llm
```

`--layout-backend` (or env `PDF_SUMMARY_LAYOUT_BACKEND`): `off` (default) / `pymupdf4llm`.
When enabled, extracts semantic layout regions for full-page pairing and boundary
refinement, and emits shadow reports
(`layout_integration.json`, `layout_pairing.json`, `layout_refinement.json`).
Candidate seeding remains unimplemented; `layout_integration.json` is report-only, while full-page pairing and boundary refinement run when enabled.
Requires `pip install -r requirements-layout.txt`; missing dependency falls back to `off`.
See `references/cli-options.md` for details.

Page parse cache is on by default (1 GiB budget) and never changes any output;
set `PDF_SKILL_PARSE_CACHE_MB=0` to disable it.

## Output Rules

- Use relative image links in generated Markdown.
- `--asset-dir` relative paths resolve next to the Markdown output file, not the current working directory: `--out out/paper.md --asset-dir assets` writes to `out/assets/`; pass an absolute path to opt out. Nesting the Markdown dir twice (e.g. `--asset-dir out/assets` with `--out out/paper.md` producing `out/out/assets/`) means the base was misunderstood. The console prints the resolved `Asset dir:` absolute path on every extraction run.
- Insert accepted Figure/Table screenshots next to their matching caption paragraph (before it when the crop sits above the caption, otherwise after); unmatched assets still go to a trailing `## 提取资产` section.
- When a screenshot is inserted, body text lines fully covered by the asset bbox are suppressed from the Markdown (explicit captions and out-of-frame text are kept); each asset's embed status (`referenced_in_markdown` / `embed_mode` / `suppressed_text_blocks`) is written back to `images/index.json`.
- Image destinations are URL-encoded on demand and caption alt text escapes backslashes and brackets, so spaces in paths and half-open-interval captions still render as valid images; file names stay untouched.
- Display-equation regions are preserved as a whole instead of scattered OCR fragments: fragments are detected conservatively and grouped per column; vertical pieces (denominators, summation limits, tall brackets, equation numbers) on the same column are included, while cross-column text, asset regions, and prose between formulas are not. A short sentence such as `We set a=1.` is not an equation. With `--images figures` a complete region is screenshotted from the original page; with images off it merges into one text fenced block. A dangling fragment whose boundary cannot be completed stays as source text and is counted under `equations.needs_review`. Body text is never replaced (misses preferred over false positives).
- Keep table screenshots when structure extraction is unavailable; do not drop tables.
- For summaries, default to Chinese unless the user asks for another language.
- Always use both the text file and Figure/Table images when writing a figure-aware summary.
- Explain important figures and tables briefly instead of listing images without interpretation.

## Extraction Capabilities

The asset extractor includes:

- Smart caption scoring using position, format, structure, and context.
- Multi-line caption merging: continuation lines across adjacent same-column text blocks (unfinished-signal plus geometry/font-size guards), verb-opened caption sentences, and hyphenated line-break rejoining guided by whole-document word-form evidence.
- Identifier parsing for numeric, roman, S-prefix, Extended Data, Chinese Figure/Table labels.
- Direction detection using local evidence, global anchor fallback, page-position heuristics, and explicit overrides.
- Baseline limiting by neighboring captions and layout text blocks.
- Figure refinement for text trimming, object alignment, column-aware X clipping, layout adjustment, autocrop, autocrop-vetoed X narrowing (native-object coverage plus in-frame text preservation guards), and figure-title recovery.
- Table refinement for multiline header recovery, rendered horizontal-rule compensation, table-band detection, width restoration, text-bbox padding, wrapped-tail preservation, far-side section-heading trimming, explicit table-note recovery below the bottom rule (including superscript digit notes with sequential-marker checks), and border-rule inclusion.
- Captionless table continuation recovery on adjacent pages when continuation markers, repeated headers, and horizontal rules agree. This runs automatically; `--allow-continued` controls repeated-caption items. Recovered fragments receive boundary checks and may require review.
- Optional semantic-layout evidence, full-page one-to-one pairing, multi-frame grouping, conservative refinement, and four-state quality reporting.
- Debug overlays showing `baseline`, `phase_a`, `phase_b`, `phase_d` (post-autocrop), and `final` regions.

## Markdown Structure Guarantees

- Reading order is decided per page: confirmed double-column pages teach column origins, sparse trailing pages inherit them, and a full-width body beside a two-column grid is read row by row instead of column by column.
- Repeated headers and footers are removed only inside the margin band; bottom numbers are treated as page numbers only when isolated from body text and consistent with a printed page sequence, so table cells and label rows keep their numbers.
- Headings, tables, and list items escape literal asterisks, backslashes, and HTML-like angle brackets exactly once, so inline bold such as `x**2`, consecutive backslashes, and escaped bullet characters survive a CommonMark round-trip.
- Crossing a column or page resets list indentation; cross-page ordered lists keep their page marker unless continuation was confirmed during extraction.
- `--layout-model-detail summary|blocks|full` controls `layout_model.json`; with both figures and tables off, an explicit level writes that file alone. Layout and derived asset paths are identity-checked before writing.

## References

Load only the reference needed for the current task:

- `references/pdf-to-markdown.md` for Markdown conversion workflow.
- `references/pdf-summary.md` for figure-aware summary workflow.
- `references/cli-options.md` for all CLI flags and extraction tuning options.
