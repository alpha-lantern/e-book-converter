/**
 * Plain-language text for parser failures and warnings. The parser writes
 * warning codes such as "ocr_no_text: OCR found no text on pages 1-3"
 * (engine/codex_engine/pipeline/extract.py) and failure text into
 * books.error_log (scripts/sync_manifest.py, scripts/run_parser.py).
 */
const GENERIC_FAILURE =
  'Something went wrong while converting this PDF. Try converting it again; if it keeps failing, the file may be damaged or protected.';

const BY_CODE: Record<string, string> = {
  no_text_layer:
    'This PDF has no selectable text (it looks like a scan). Scanned PDFs are not fully supported yet.',
  ocr_no_text:
    'This PDF looks scanned, and no text could be recognised in it. Try a clearer scan or a PDF with selectable text.',
  ocr_unavailable:
    'This PDF looks scanned, and text recognition was not available for it. Try again later or use a PDF with selectable text.',
  ocr_failed: 'Text recognition failed on some pages. Try converting again, or use a PDF with selectable text.',
  ocr_low_confidence: 'Some scanned pages were hard to read, so their text may contain mistakes.',
  ocr_language_missing: 'The language of some scanned pages is not supported yet, so their text could not be read.',
  ocr_skipped: 'Some scanned pages were not read because the book is too long for text recognition.',
  image_skipped: 'Some images could not be kept.',
};

/** Friendly message for a failed book. Never shows raw technical output. */
export function friendlyFailure(errorMessage: string | null | undefined): string {
  const text = (errorMessage ?? '').trim();
  if (!text) return GENERIC_FAILURE;
  const code = /^([a-z][a-z_]*):/.exec(text)?.[1];
  if (code && BY_CODE[code]) return BY_CODE[code];
  // Messages the pipeline writes for people (sync_manifest.py) are already plain.
  if (/^This PDF\b/.test(text) && text.length < 300 && !/[\n{}<>]/.test(text)) return text;
  return GENERIC_FAILURE;
}

/** Friendly text for one manifest warning, or null when it is not worth showing. */
export function friendlyWarning(warning: string): string | null {
  const code = /^([a-z][a-z_]*):/.exec(warning.trim())?.[1];
  return code ? (BY_CODE[code] ?? null) : null;
}

/**
 * What of books.error_log may reach the UI: a warning-code line or a plain
 * "This PDF ..." sentence. Anything else (stack traces, internal errors) is
 * dropped, and the UI shows the generic message.
 */
export function safeErrorLog(errorLog: string | null | undefined): string | null {
  const text = (errorLog ?? '').trim();
  if (!text) return null;
  const firstLine = text.split('\n', 1)[0].slice(0, 300);
  const code = /^([a-z][a-z_]*):/.exec(firstLine)?.[1];
  if (code && BY_CODE[code]) return firstLine;
  if (/^This PDF\b/.test(text) && text.length < 300 && !/[\n{}<>]/.test(text)) return text;
  return null;
}
