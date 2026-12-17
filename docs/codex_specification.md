# Codex Specification

This document describes the semantic data structure of a **Codex Manifest**, the core output of the Project Codex Semantic Parser.

> **Authoritative source:** the generated JSON Schema at `packages/codex-ui/src/types/codex.schema.json` (generated from the Pydantic models in `engine/codex_engine/models.py`) is the source of truth for the manifest format. This page is a human-readable overview and may lag behind it; where they disagree, the schema wins.

## 1. Overview

A Codex Manifest is a JSON-serializable structure that represents the structured content of a book. It is designed for high-performance rendering and efficient synthesis in the frontend.

## 2. Core Models

### `CodexManifest`
The root container for a document.

| Property | Type | Description |
| :--- | :--- | :--- |
| `version` | `str` | Engine version that produced the manifest. |
| `meta` | `CodexMeta` | Document metadata (title, author, etc). |
| `blocks` | `List[CodexBlock]` | Ordered sequence of content blocks. |
| `assets` | `Dict` | Mapping of asset names to their optimized URLs or identifiers. |

### `CodexMeta`
The document-level metadata container.

| Property | Type | Description |
| :--- | :--- | :--- |
| `title` | `str` | The display title of the book. |
| `author` | `str` | The credited author. |
| `description`| `str \| null` | Internal/Technical summary. |
| `base_size` | `float` | Reference (body) font size used for heuristic scoring. |
| `chapters` | `List[CodexChapter]` | Table of contents entries (`title`, `page`), detected from heading blocks. |
| `seo` | `CodexSEO` | Nested SEO optimization fields. |
| `warnings` | `List[str]` | Problems found while parsing, as `"code: message"` strings (for example `no_text_layer: ...` for pages left without text, `ocr_used: ...`, `image_skipped: ...`; OCR codes are listed in section 3). Omitted when empty. |

### `CodexSEO`
Crawler-specific metadata.

| Property | Type | Description |
| :--- | :--- | :--- |
| `title` | `str` | SEO Title (max 60 chars). |
| `description`| `str` | Meta description (max 160 chars). |
| `keywords` | `List[str]` | Semantic tags for indexing. |
| `canonical_url` | `str \| null` | Canonical URL for the published book. |
| `og_image` | `str \| null` | Open Graph image URL. |

### `CodexBlock`
The atomic unit of content.

| Property | Type | Description |
| :--- | :--- | :--- |
| `id` | `string` | Unique block id: 1-64 chars of `[A-Za-z0-9_-]`. The parser generates UUID4 strings; the editor generates `b-<10 chars>`. |
| `type` | `CodexBlockType` | Enum: `h1`-`h6`, `p`, `li`, `caption`, `image`, `widget`. The v2 parser emits all of these except `widget`; the legacy v1 parser emits only `h1`-`h3` and `p`. |
| `content` | `str` | Block text with inline markdown (`**bold**`, `*italic*`). For `image` blocks, the same text as `alt`. |
| `page` | `int` | 1-based source PDF page number. |
| `style` | `CodexStyle` | Specialized style model. |
| `bbox` | `CodexBBox` | Physical coordinates `(x0, y0, x1, y1)`. |
| `level` | `1`-`6` \| omitted | Headings only: explicit level overriding the one implied by `type`. |
| `list` | `CodexListInfo` \| omitted | `li` blocks only: list membership and nesting (see below). |
| `src` | `str` \| omitted | `image` blocks only: image path relative to the manifest, `assets/<id>.webp`. |
| `alt` | `str` \| omitted | `image` blocks only: alternative text (may be empty). |
| `aspect_ratio` | `float > 0` \| omitted | `image` blocks only: width / height, so the reader can reserve space before the image loads. |
| `properties` | `object` \| omitted | `widget` blocks only: free-form widget configuration (e.g. `widget_type`, `video_id`). |

Optional fields are omitted from the JSON when unset, so text-only manifests stay compact.

### `CodexListInfo`
List membership of an `li` block. Consecutive `li` blocks with the same `list_id` form one list; `depth` nests items. The printed marker (bullet, number) is not stored: the reader renders native `<ul>`/`<ol>` markers.

| Property | Type | Description |
| :--- | :--- | :--- |
| `ordered` | `bool` | Numbered (`<ol>`) or bulleted (`<ul>`) list. |
| `list_id` | `int >= 0` | Identifier shared by the items of one list. |
| `depth` | `int` 0-8 | Nesting level, 0 = top level (default 0). |

### `CodexStyle`
A specialized model for CSS-like attributes to minimize memory footprint.

- `font_size`: float (points/pixels)
- `font_weight`: string (e.g., "bold", "normal")
- `line_height`: float
- `color`: string (hex/rgba)
- `text_align`: string ("left", "center", "right", "justify")
- `margin_top` / `margin_bottom`: float
- `font_family`: string
- `text_decoration`: string
- `font_style`: string

## 3. Data Extraction Pipeline

The default parser is the staged **v2 pipeline** in `engine/codex_engine/pipeline/`: extract → furniture → layout → structure → [optional AI enhancer] → assemble. The intermediate data contract between the stages is defined in `engine/codex_engine/pipeline/ir.py`; the mapping to the manifest is described in `pipeline/assemble.py`. Pages without a usable text layer (scanned PDFs, text converted to vector outlines) are read with OCR when Tesseract is installed (`CODEX_OCR=auto`, the default; settings are documented in the OCR section of `pipeline/extract.py` and in the README).

Each IR page records where its text came from in `Page.text_source`:

| Value | Meaning |
| --- | --- |
| `pdf` | The PDF's own text layer. Always used when it is usable; such pages are never OCR'd. |
| `ocr` | The page had no usable text layer and OCR recovered text. Spans have no font, bold, italic or color information; sizes are estimated from glyph boxes. The scan image of such a page is not emitted as an image block. |
| `none` | No text: OCR was off, unavailable, skipped by a limit, failed, or found nothing. |

Text-source warnings (`code: message`):

| Code | When |
| --- | --- |
| `no_text_layer` | Pages left without text (scanned or outlined, OCR did not recover them). |
| `ocr_unavailable` | Textless pages were found but Tesseract or its language data is not installed. |
| `ocr_language_missing` | Some requested OCR languages have no installed data; the others were used. |
| `ocr_used` | Pages whose text comes from OCR. |
| `ocr_low_confidence` | OCR'd pages where most words look misread (heuristic). |
| `ocr_no_text` | OCR ran but found no text. |
| `ocr_failed` | OCR raised an error on these pages. |
| `ocr_skipped` | Pages not OCR'd because of the page or time limit. |

The hosted sync marks a book failed (with a message for the user) when the manifest has a `no_text_layer` warning and no text blocks at all.

### Legacy v1 parser: streaming extraction
The legacy v1 parser (`--pipeline v1`) uses a **generator-based extraction layer** (`extractor.py`).

1. **Metadata Yield**: The stream starts by yielding the PDF's internal metadata (Title, Author).
2. **Span Yielding**: Individual text spans are transformed into the internal Codex format and yielded page-by-page.
3. **Current limitation**: the v1 CLI path still collects all spans into memory before classification, because base font size is computed over the whole document.

## 4. Performance Optimizations

### O(1) Block Lookups
The `CodexManifest` exposes a runtime-only `block_map` property: a read-only mapping for O(1) lookup of a block by its id (a `uuid.UUID` key is accepted too). It is backed by a private, self-healing id→index cache (rebuilt once if `blocks` changed) and is **not** part of the serialized JSON or the JSON Schema.

### Typed Styles
Styles are enforced via the `CodexStyle` model rather than arbitrary dictionaries, so validation happens at the parser level and every style key is known in advance.
