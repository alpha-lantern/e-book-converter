# Codex Specification

This document describes the semantic data structure of a **Codex Manifest**, the core output of the Project Codex Semantic Parser.

> **Authoritative source:** the generated JSON Schema at `reader/src/types/codex.schema.json` (generated from the Pydantic models in `engine/codex_engine/models.py`) is the source of truth for the manifest format. This page is a human-readable overview and may lag behind it; where they disagree, the schema wins.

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
| `block_map` | `Dict[UUID, CodexBlock]` | Computed mapping of block IDs for O(1) lookups (also included in serialized JSON). |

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
| `id` | `UUID` | Unique identifier (V4). |
| `type` | `CodexBlockType` | Enum: `h1`, `h2`, `h3`, `p`, `image`, `widget`. The parser currently emits only text blocks (`h1`-`h3`, `p`); image extraction is not implemented yet. |
| `content` | `str` | The raw text or asset reference. |
| `page` | `int` | 1-based source PDF page number. |
| `style` | `CodexStyle` | Specialized style model. |
| `bbox` | `CodexBBox` | Physical coordinates `(x0, y0, x1, y1)`. |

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

### Streaming Extraction
To handle large PDF files without memory exhaustion, the engine uses a **generator-based extraction layer** (`extractor.py`).

1. **Metadata Yield**: The stream starts by yielding the PDF's internal metadata (Title, Author).
2. **Span Yielding**: Individual text spans are transformed into the internal Codex format and yielded page-by-page.
3. **Current limitation**: the CLI (`codex_engine.main`) still collects all spans into memory before classification, because base font size is computed over the whole document. The streaming extractor makes incremental processing possible, but it is not used that way yet.

## 4. Performance Optimizations

### O(1) Block Lookups
The `CodexManifest` includes a `block_map` property (implemented via Pydantic `@computed_field`) for O(1) lookup of a block by its UUID. Note that it is rebuilt on every access (not cached) and is emitted into the serialized JSON alongside `blocks`.

### Typed Styles
Styles are enforced via the `CodexStyle` model rather than arbitrary dictionaries, so validation happens at the parser level and every style key is known in advance.
