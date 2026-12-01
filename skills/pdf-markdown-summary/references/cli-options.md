# CLI Options Reference

Complete reference for every entry point and its command-line options. Use this when you need to tune extraction, override caption direction, or understand what a flag does. For workflow-level guidance see `pdf-to-markdown.md` and `pdf-summary.md`.

## Entry Points

The skill exposes three high-level entry points and one low-level extraction engine:

| Script | Purpose | Layer |
| --- | --- | --- |
| `scripts/pdf_to_markdown.py` | PDF → structured Markdown (text-first) | High level |
| `scripts/summarize_pdf.py` | PDF → summary assets (plain text + figure PNGs + `index.json`) | High level |
| `scripts/process_pdf.py` | Runs Markdown conversion then reuses those assets for summary | High level (auto-reuses first extraction) |
| `scripts/extract_pdf_assets.py` | Figure/table screenshot extraction engine | Low level (called by `summarize`, also runnable standalone for tuning) |

The high-level shims live in `scripts/` and load their implementation from `scripts/core/` via importlib. `extract_pdf_assets` has the most flags and is the primary tuning surface.

## pdf_to_markdown

| Flag | Type | Default | Purpose |
| --- | --- | --- | --- |
| `--pdf` | str | required | Source PDF path |
| `--out` | str | `<stem>.md` | Output Markdown path |
| `--asset-dir` | str | `images` | Image asset directory; relative paths resolve next to the Markdown output file (`--out out/paper.md --asset-dir assets` → `out/assets/`), absolute paths used as-is; the console prints the resolved absolute `Asset dir:` each run |
| `--report-json` | str | none | Conversion report JSON output path |
| `--blocks-json` | str | none | Markdown blocks JSON output path |
| `--tables` | enum | `off` | Table handling: `off` / `auto` / `screenshot` / `structure` — `auto`, `screenshot`, and `structure` currently behave identically (screenshot export); `structure` is a roadmap placeholder, not yet implemented |
| `--images` | enum | `figures` | Image mode: `off` / `figures` — 默认提取 Figure，仅显式传 `off` 才关闭 |
| `--ocr` | enum | `off` | OCR mode: `off` / `auto` / `force` — currently a pure no-op; it only records a `not_implemented` status in the conversion report |
| `--preset` | enum | `robust` | Asset extraction preset (only `robust`) |
| `--allow-continued` | flag | off | Allow repeated-caption continuation items; matching captionless table pages are recovered automatically |
| `--layout-model-detail` | enum | none | `layout_model.json` detail: `summary` / `blocks` / `full`; when omitted, asset extraction runs at `blocks`. `full` disables text truncation and exports every line-level text unit. An explicit value also exports the layout model when both `--images off` and `--tables off` are set; that layout-only run writes `layout_model.json` alone and leaves `index.json` and existing figure/table PNGs untouched. Before writing, the CLI rejects layout paths that resolve to the source PDF or another output, including link aliases |
| `--layout-backend` | enum | none | Optional semantic layout backend forwarded to asset extraction: `off` / `pymupdf4llm`. When omitted, follows `PDF_SUMMARY_LAYOUT_BACKEND` (default `off`) |

## summarize_pdf

| Flag | Type | Default | Purpose |
| --- | --- | --- | --- |
| `--pdf` | str | required | Source PDF path |
| `--preset` | enum | `robust` | Parameter preset (only `robust`) |
| `--allow-continued` | flag | off | Allow repeated-caption continuation items; matching captionless table pages are recovered automatically |
| `--out-dir` | str | `<pdf-dir>/images` | Image output directory |
| `--text-path` | str | none | Prepared plain-text path (used by reuse mode) |
| `--reuse-existing` | flag | off | Reuse an existing `index.json` + text file instead of extracting again (`process_pdf` sets this automatically). The index must belong to the current PDF: it records the source PDF name and a `sha256:` content hash, and reuse is refused with exit 1 when either mismatches (another PDF in the same default `images/` dir, or a same-named PDF whose content changed). `--text-path` must be a regular file distinct from the source PDF; missing images, unreadable text, or text that does not belong to this PDF also fail with exit 1 |
| `--layout-model-detail` | enum | none | Forwarded to asset extraction when not reusing: `summary` / `blocks` / `full`. When omitted, extraction uses `blocks` |
| `--layout-backend` | enum | none | Optional semantic layout backend forwarded to asset extraction: `off` / `pymupdf4llm`. When omitted, follows `PDF_SUMMARY_LAYOUT_BACKEND` |

## process_pdf

| Flag | Type | Default | Purpose |
| --- | --- | --- | --- |
| `--pdf` | str | required | Source PDF path |
| `--out` | str | `<stem>.md` | Output Markdown path |
| `--asset-dir` | str | `images` | Image asset directory (relative paths resolve next to the Markdown output file, same convention as `pdf_to_markdown`) |
| `--preset` | enum | `robust` | Parameter preset |
| `--allow-continued` | flag | off | Allow repeated-caption continuation items; matching captionless table pages are recovered automatically |
| `--ocr` | enum | `off` | OCR mode (same as above: currently a pure no-op) |
| `--report-json` | str | none | Conversion report JSON output path, forwarded to `pdf_to_markdown` |
| `--blocks-json` | str | none | Markdown blocks JSON output path, forwarded to `pdf_to_markdown` |
| `--layout-model-detail` | enum | none | Forward the selected `summary` / `blocks` / `full` layout detail level to `pdf_to_markdown`. When omitted, asset extraction still writes `layout_model.json` at `blocks` |
| `--layout-backend` | enum | none | Optional semantic layout backend forwarded to `pdf_to_markdown`: `off` / `pymupdf4llm`. When omitted, follows `PDF_SUMMARY_LAYOUT_BACKEND` |

`process_pdf` computes asset/text paths that match `pdf_to_markdown`, then invokes `summarize_pdf` with `--reuse-existing` so the PDF is parsed only once.

## extract_pdf_assets

Flags are grouped below to match their function in the source. Most flags are already given sane defaults by `--preset robust`; adjust a group only when a specific PDF needs it.

> Note on defaults: the `Default` column in the tables below shows the raw argparse defaults. `--preset robust` overrides several of them, so the values that actually take effect under the preset are:
>
> - `--clip-height` 520 (raw default 650), `--margin-x` 26 (raw default 20), `--caption-gap` 6 (raw default 5).
> - `--text-trim`, `--autocrop`, and `--autocrop-mask-text` are enabled by the preset (raw default off for each).
> - Table-specific values (`--table-clip-height` 520, `--table-margin-x` 26, `--table-caption-gap` 6) already match the raw defaults.
>
> The preset only fills parameters that were not explicitly passed on the command line, including negative flags and aliases mapped to a different argparse `dest`.
>
> Geometry flags are validated at parse time: `--dpi` must be a positive integer, and `--clip-height` / `--table-clip-height` must be positive finite floats (`nan`/`inf` rejected). Invalid values abort with an argparse error (exit code 2) before any output directory is created.

### Input / Output

| Flag | Type | Default | Purpose |
| --- | --- | --- | --- |
| `--pdf` | str | required | PDF path |
| `--preset` | enum | none | Parameter preset (`robust`) |
| `--out-text` | str | none | Plain text output path (`.txt`) |
| `--out-dir` | str | none | PNG output directory |
| `--manifest` | str | none | CSV manifest output path |
| `--index-json` | str | none | `index.json` output path |
| `--prune-images` / `--no-prune-images` | flag | enabled | Remove unindexed `Figure_*/Table_*` PNGs only if present before this run and unchanged; preserve new or modified files |

### Rendering & Clipping (Figure)

| Flag | Type | Default | Purpose |
| --- | --- | --- | --- |
| `--dpi` | int | 300 | Render DPI |
| `--clip-height` | float | 650.0 | Clip window height (pt) |
| `--margin-x` | float | 20.0 | Horizontal margin (pt) |
| `--caption-gap` | float | 5.0 | Gap between caption and crop (pt) |
| `--max-caption-chars` | int | 160 | Max caption chars used in filename |
| `--max-caption-words` | int | 12 | Max words used in filename |
| `--min-figure` / `--max-figure` | int | 1 / 999 | Figure number range to extract |
| `--include-figures` / `--no-figures` | flag | enabled | Enable or disable Figure extraction; high-level `pdf_to_markdown --images off` passes `--no-figures` automatically |

### Autocrop

| Flag | Type | Default | Purpose |
| --- | --- | --- | --- |
| `--autocrop` | flag | off | Enable figure autocrop |
| `--autocrop-pad` | int | 30 | Autocrop padding (px) |
| `--autocrop-white-th` (`--autocrop-white-threshold` alias) | int | 250 | White detection threshold |

### Direction Override (Figure)

| Flag | Type | Default | Purpose |
| --- | --- | --- | --- |
| `--below` | str | "" | Figure ids to crop BELOW captions (e.g. `2,3,S1`) |
| `--above` | str | "" | Figure ids to crop ABOVE captions (e.g. `1,4`) |
| `--allow-continued` | flag | off | Allow repeated-caption continuation items; matching captionless table pages are recovered automatically |

Use `--below`/`--above` to force a direction when automatic detection picks the wrong side. Identifiers support plain numbers, S-prefix (`S1`), and roman numerals.

### Phase A: text-trim

| Flag | Type | Default | Purpose |
| --- | --- | --- | --- |
| `--text-trim` | flag | off | Enable text trim |
| `--text-trim-width-ratio` | float | 0.5 | Text trim width ratio |
| `--text-trim-font-min` | float | 7.0 | Min font size for masking |
| `--text-trim-font-max` | float | 16.0 | Max font size for masking |
| `--text-trim-gap` | float | 6.0 | Gap for text trim (pt) |
| `--adjacent-th` | float | 24.0 | Adjacency threshold (pt) |

### Phase B: objects

| Flag | Type | Default | Purpose |
| --- | --- | --- | --- |
| `--object-pad` | float | 8.0 | Object padding (pt) |
| `--object-min-area-ratio` | float | 0.012 | Min area ratio for an object region |
| `--object-merge-gap` | float | 6.0 | Object merge gap (pt) |

### Phase D: text-mask assisted autocrop

| Flag | Type | Default | Purpose |
| --- | --- | --- | --- |
| `--autocrop-mask-text` | flag | off | Mask text for autocrop |
| `--mask-font-max` | float | 14.0 | Max font size to mask |
| `--mask-width-ratio` | float | 0.5 | Mask width ratio |
| `--mask-top-frac` | float | 0.6 | Near-side (caption side) fraction to mask |

> Phase C (far-side paragraph handling) is internal layout logic and has no exposed flags.

### Safety

| Flag | Type | Default | Purpose |
| --- | --- | --- | --- |
| `--no-refine` | str | "" | Comma-separated figure/table ids to disable refinements (applies to both Figure and Table paths) |
| `--refine-near-edge-only` / `--no-refine-near-edge-only` | flag | enabled (`--refine-near-edge-only` default True) | Only adjust the near-caption edge, leave the far edge alone; use `--no-refine-near-edge-only` to allow far-edge adjustments |

### Tables

| Flag | Type | Default | Purpose |
| --- | --- | --- | --- |
| `--include-tables` / `--no-tables` | flag | enabled | Enable table extraction |
| `--table-clip-height` | float | 520.0 | Table clip height (pt) |
| `--table-margin-x` | float | 26.0 | Table horizontal margin (pt) |
| `--table-caption-gap` | float | 6.0 | Table caption gap (pt) |
| `--t-below` / `--t-above` | str | "" | Force table direction override by id |
| `--table-autocrop` / `--no-table-autocrop` | flag | enabled | Table autocrop |
| `--table-autocrop-pad` | int | 20 | Table autocrop padding (px) |
| `--table-adjacent-th` | float | 28.0 | Table adjacency threshold (pt) |
| `--table-object-min-area-ratio` | float | 0.005 | Table object min area ratio |
| `--table-object-merge-gap` | float | 4.0 | Table object merge gap |

### Smart Detection & Layout

| Flag | Type | Default | Purpose |
| --- | --- | --- | --- |
| `--smart-caption-detection` / `--no-smart-caption-detection` | flag | enabled | Smart caption detection (position/format/structure/context scoring) |
| `--debug-captions` | flag | off | Print caption scoring details |
| `--debug-visual` | flag | off | Emit debug overlay images showing clip regions |
| `--adaptive-line-height` / `--no-adaptive-line-height` | flag | enabled | Adaptive line height |
| `--layout-driven` | enum | `on` | Layout-driven mode: `auto` / `on` / `off` (column detection, double-column awareness). A two-column result from the layout model is kept only when the text layer's document-level detection agrees, so side-by-side tables on a single-column page never squeeze a full-width figure into half a page |
| `--layout-model-detail` | enum | `blocks` | `layout_model.json` detail: `summary` / `blocks` / `full`; `full` disables text truncation and exports every line-level text unit. Before writing, layout and derived asset paths are identity-checked: a path that resolves to the source PDF or another output is rejected |
| `--layout-backend` | enum | `off` | Optional semantic layout backend: `off` / `pymupdf4llm` (default `off`; also `PDF_SUMMARY_LAYOUT_BACKEND`). When enabled, emits shadow reports (`layout_integration.json`, `layout_pairing.json`, `layout_refinement.json`) and may refine crops; dependency via `requirements-layout.txt`, missing dep falls back to `off` |

### Logging

| Flag | Type | Default | Purpose |
| --- | --- | --- | --- |
| `--log-level` | enum | INFO | Log level: `DEBUG` / `INFO` / `WARNING` / `ERROR` |
| `--log-file` | str | none | Log file path |
| `--log-jsonl` | str | none | Structured JSONL log path |

### Page Parse Cache (Environment Variables)

`get_text("dict")`, `get_text("text")` and `get_drawings()` results are cached in-process per file, page and call, and shared across re-opens of the same PDF within one run. The cache does not change any output. There are no CLI flags for it; both variables are read once at import.

| Variable | Default | Purpose |
| --- | --- | --- |
| `PDF_SKILL_PARSE_CACHE_MB` | `1024` | Cache budget in MiB; `0` disables caching, a non-integer value falls back to the default. Entries are evicted least-recently-used first; a single entry larger than the budget is not cached. |
| `PDF_SKILL_CACHE_MUTATION_CHECK` | unset | Debug guard: truthy values (`1` / `true` / `yes` / `on`, case-insensitive) enable it; `0` / `false` / `no` / `off` / empty disable it. Every cache hit is fingerprinted and compared with the stored value; a caller that mutated the cached object in place raises `RuntimeError`. Slows extraction, so use it for regression tests and debugging only |

A hit is served only when the page state (content streams digest, rotation, crop and media box) still matches and the file identity (real path, device/inode, size, modification/status time) is unchanged. In-memory documents are never cached. The first `get_text("dict")` on a page in each document instance is always executed for real, because it changes how MuPDF renders that page afterwards and figure screenshots must stay byte-identical.

## Common Tuning Scenarios

- **Wrong caption direction (figure cropped on the wrong side):** add the id to `--below` or `--above` (or `--t-below`/`--t-above` for tables).
- **Table truncated mid-way:** raise `--table-clip-height`; if rows stop at a group gap, the band-bridging logic already handles strong rows.
- **Body text leaking into a figure:** raise `--caption-gap`, or enable `--text-trim` / `--autocrop-mask-text`.
- **Double-column PDF:** keep `--layout-driven on` (default); this enables column-aware clipping.
- **Diagnose a bad crop:** add `--debug-captions` (scoring) and `--debug-visual` (overlay images) to inspect what the pipeline decided.

## Roadmap Flags (Reserved)

These flags are accepted but not yet wired into the pipeline:

- `--ocr` (all entry points) — OCR fallback for scanned PDFs; currently a pure no-op that only records a `not_implemented` status in the conversion report.
- `--tables structure` — structured table parsing; today `structure` behaves the same as `auto`/`screenshot` (screenshot export) and remains a roadmap placeholder.
