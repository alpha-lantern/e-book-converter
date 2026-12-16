/**
 * Upload rules, kept in step with the server:
 *  - raw_pdfs bucket: 50 MiB, application/pdf only
 *    (supabase/migrations/20261215000000_security_hardening.sql, 3a);
 *  - object path <uid>/<name>_<uuid>.pdf and slug shape enforced by
 *    books_guard_insert() and trigger-parser/validation.ts.
 */
export const MAX_PDF_BYTES = 52_428_800; // 50 MiB
export const MAX_PDF_LABEL = '50 MB';

export type FileProblem = 'not_pdf' | 'empty' | 'too_large';

export function fileProblemMessage(problem: FileProblem): string {
  switch (problem) {
    case 'not_pdf':
      return 'Only PDF files can be converted. Choose a file ending in .pdf.';
    case 'empty':
      return 'This file is empty. Choose another PDF.';
    case 'too_large':
      return `This PDF is larger than ${MAX_PDF_LABEL}. Try compressing it or splitting it into parts.`;
  }
}

/** Cheap checks on name, type and size (no file read). */
export function quickFileProblem(file: Pick<File, 'name' | 'type' | 'size'>): FileProblem | null {
  const isPdfName = /\.pdf$/i.test(file.name);
  const typeOk = file.type === '' || file.type === 'application/pdf';
  if (!isPdfName || !typeOk) return 'not_pdf';
  if (file.size === 0) return 'empty';
  if (file.size > MAX_PDF_BYTES) return 'too_large';
  return null;
}

async function readHead(file: Blob, n: number): Promise<Uint8Array> {
  const slice = file.slice(0, n);
  if (typeof slice.arrayBuffer === 'function') return new Uint8Array(await slice.arrayBuffer());
  // Older DOM shims (e.g. some test environments) lack Blob.arrayBuffer.
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(new Uint8Array(reader.result as ArrayBuffer));
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(slice);
  });
}

/** Full client check: quick checks plus the %PDF- signature. */
export async function findFileProblem(file: File): Promise<FileProblem | null> {
  const quick = quickFileProblem(file);
  if (quick) return quick;
  const head = await readHead(file, 5);
  const magic = String.fromCharCode(...head);
  return magic === '%PDF-' ? null : 'not_pdf';
}

/** File name without extension, used as the initial book title. */
export function titleFromFileName(name: string): string {
  const base = name.replace(/\.[^.]*$/, '').trim();
  return (base || 'Untitled book').slice(0, 200);
}

/** Lowercase dash-separated name matching [a-z0-9]+(-[a-z0-9]+)*. */
export function sanitizeName(name: string): string {
  const s = name
    .replace(/\.[^.]*$/, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 80)
    .replace(/-+$/g, '');
  return s || 'ebook';
}
