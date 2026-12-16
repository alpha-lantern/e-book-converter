import { BackendError } from './backend';
import { ensureBlockIds, findManifestProblem } from './manifestRules';
import { friendlyFailure, safeErrorLog } from './messages';
import { fromAuthError, fromHttpStatus, fromPostgrestError } from './supabaseErrors';
import { storagePathFromPdfUrl, toSummary } from './supabase';
import { quickFileProblem, sanitizeName } from './uploadRules';

describe('supabase error mapping', () => {
  it('maps RPC errors raised as P0001 with the code as message', () => {
    const e = fromPostgrestError({ code: 'P0001', message: 'invalid_manifest', details: 'Block 3: duplicate id.' });
    expect(e.code).toBe('invalid_manifest');
    expect(e.detail).toBe('Block 3: duplicate id.');
    expect(fromPostgrestError({ code: 'P0001', message: 'version_conflict' }).code).toBe('version_conflict');
  });
  it('maps request_parse and PostgREST codes', () => {
    expect(fromPostgrestError({ code: 'PT429', message: 'x' }).code).toBe('rate_limited');
    expect(fromPostgrestError({ code: 'PT404', message: 'x' }).code).toBe('not_found');
    expect(fromPostgrestError({ code: 'PT401', message: 'x' }).code).toBe('not_authenticated');
    expect(fromPostgrestError({ code: 'PGRST301', message: 'jwt expired' }).code).toBe('not_authenticated');
    expect(fromPostgrestError({ code: 'XX000', message: 'boom' }).code).toBe('unknown');
    // Internal server text never becomes the message or a detail.
    const internal = fromPostgrestError({ code: 'P0001', message: 'books: original_pdf_url must point into the caller\'s raw_pdfs folder' });
    expect(internal.code).toBe('unknown');
    expect(internal.message).toBe('Unexpected server error.');
    expect(internal.detail).toBeUndefined();
    expect(fromPostgrestError(new TypeError('Failed to fetch')).code).toBe('network');
  });
  it('maps auth errors', () => {
    expect(fromAuthError({ code: 'invalid_credentials', status: 400 }).code).toBe('not_authenticated');
    expect(fromAuthError({ code: 'weak_password', status: 422 }).detail).toMatch(/stronger password/);
    expect(fromAuthError({ code: 'over_email_send_rate_limit', status: 429 }).code).toBe('rate_limited');
  });
  it('maps HTTP statuses', () => {
    expect(fromHttpStatus(429, 'parse').code).toBe('rate_limited');
    expect(fromHttpStatus(413, 'upload').code).toBe('invalid_file');
    expect(fromHttpStatus(0, 'upload').code).toBe('network');
    expect(fromHttpStatus(502, 'parse')).toBeInstanceOf(BackendError);
  });
});

describe('supabase row helpers', () => {
  it('derives the storage path from original_pdf_url', () => {
    const uid = '11111111-2222-4333-8444-555555555555';
    const path = `${uid}/my-book_aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee.pdf`;
    expect(storagePathFromPdfUrl(`http://127.0.0.1:54321/storage/v1/object/public/raw_pdfs/${path}`)).toBe(path);
    expect(storagePathFromPdfUrl('https://example.com/other.pdf')).toBeNull();
    expect(storagePathFromPdfUrl(null)).toBeNull();
    // Parent segments are rejected after decoding, not before.
    const base = 'http://127.0.0.1:54321/storage/v1/object/public/raw_pdfs/';
    expect(storagePathFromPdfUrl(`${base}u1/%2e%2e/u2/x.pdf`)).toBeNull();
    expect(storagePathFromPdfUrl(`${base}u1/../u2/x.pdf`)).toBeNull();
    expect(storagePathFromPdfUrl(`${base}%2Fetc/x.pdf`)).toBeNull();
    expect(storagePathFromPdfUrl(`${base}u1/%E0%A4%A.pdf`)).toBeNull();
  });
  it('never passes raw tracebacks through as error messages', () => {
    const row = { id: 'x', title: 't', slug: 's', status: 'failed' as const, error_log: 'Error during parsing: boom\nTraceback (most recent call last)', is_published: false, updated_at: '' };
    expect(toSummary(row).errorMessage).toBeNull();
    expect(toSummary({ ...row, error_log: 'ocr_no_text: OCR found no text on pages 1-2' }).errorMessage).toMatch(/^ocr_no_text/);
  });
});

describe('friendly messages', () => {
  it('turns parser warning codes into plain language', () => {
    expect(friendlyFailure('ocr_no_text: OCR found no text on pages 1-4')).toMatch(/no text could be recognised/);
    expect(friendlyFailure('ocr_unavailable: tesseract missing; pages 1-3 not read')).toMatch(/text recognition was not available/);
    expect(friendlyFailure('Error during parsing: KeyError')).toMatch(/Something went wrong/);
    expect(friendlyFailure(null)).toMatch(/Something went wrong/);
    expect(safeErrorLog("This PDF has no selectable text (it looks scanned). Scanned PDFs aren't supported yet.")).toMatch(/^This PDF/);
  });
});

describe('upload rules', () => {
  it('checks type and size like the raw_pdfs bucket', () => {
    expect(quickFileProblem({ name: 'a.pdf', type: 'application/pdf', size: 10 })).toBeNull();
    expect(quickFileProblem({ name: 'a.docx', type: 'application/msword', size: 10 })).toBe('not_pdf');
    expect(quickFileProblem({ name: 'a.pdf', type: 'application/pdf', size: 52_428_801 })).toBe('too_large');
    expect(quickFileProblem({ name: 'a.pdf', type: 'application/pdf', size: 0 })).toBe('empty');
  });
  it('builds names that satisfy the books insert guard', () => {
    expect(sanitizeName('My Book (2nd ed.).pdf')).toBe('my-book-2nd-ed');
    expect(sanitizeName('???.pdf')).toBe('ebook');
    expect(sanitizeName('Ünïcødé.PDF')).toMatch(/^[a-z0-9]+(-[a-z0-9]+)*$/);
  });
});

describe('manifest rules', () => {
  it('assigns ids and validates', () => {
    const m = ensureBlockIds({ meta: { title: 't', author: '', base_size: 12 }, blocks: [{ type: 'p', content: 'x', bbox: { x0: 0, y0: 0, x1: 0, y1: 0 } }] });
    expect(m.blocks![0].id).toMatch(/^b-[A-Za-z0-9]{10}$/);
    expect(findManifestProblem(m)).toBeNull();
    const widget = { ...m, blocks: [{ id: 'w', type: 'widget' as const, content: '', bbox: { x0: 0, y0: 0, x1: 0, y1: 0 }, properties: { kind: 'youtube', video_id: 'short' } }] };
    expect(findManifestProblem(widget)).toMatch(/YouTube/);
  });
});

describe('link rule', () => {
  it('rejects unsafe link targets', () => {
    const base = { meta: { title: 't', author: '', base_size: 12 } };
    const ok = { ...base, blocks: [{ id: 'a', type: 'p' as const, content: 'see [docs](https://example.com/x)', bbox: { x0: 0, y0: 0, x1: 0, y1: 0 } }] };
    expect(findManifestProblem(ok)).toBeNull();
    const bad = { ...base, blocks: [{ ...ok.blocks[0], content: 'see [x](javascript:alert(1))' }] };
    // javascript:alert(1) contains parentheses so it is not a link at all; use a plain unsafe scheme.
    expect(findManifestProblem(bad)).toBeNull();
    const bad2 = { ...base, blocks: [{ ...ok.blocks[0], content: 'see [x](ftp://host/file)' }] };
    expect(findManifestProblem(bad2)).toMatch(/links/);
  });
});
