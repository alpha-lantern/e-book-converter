import { useRef, useState, type DragEvent } from 'react';
import { useBackend } from '../app/BackendContext';
import { Alert } from '../components/Alert';
import { BackendError, type BookSummary } from '../data/backend';
import { fileProblemMessage, findFileProblem, MAX_PDF_LABEL } from '../data/uploadRules';
import { btn, cx } from '../shared/ui';

function formatSize(bytes: number): string {
  return bytes >= 1024 * 1024 ? `${(bytes / (1024 * 1024)).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

function uploadErrorText(err: unknown): string {
  if (err instanceof BackendError) {
    if (err.detail) return err.detail;
    if (err.code === 'rate_limited') return 'You have converted many books recently. Try again later.';
    if (err.code === 'network') return 'The upload was interrupted. Check your connection and try again.';
    if (err.code === 'not_authenticated') return 'Your session has ended. Sign in again, then retry.';
  }
  return 'The upload failed. Try again.';
}

/** Drag-and-drop or picker upload with client-side checks matching the server limits. */
export function UploadPanel({ onUploaded, onClose }: { onUploaded(book: BookSummary): void; onClose?(): void }) {
  const { backend } = useBackend();
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  const busy = progress !== null && !done && !error;

  async function start(f: File) {
    setFile(f);
    setError(null);
    setDone(null);
    const problem = await findFileProblem(f);
    if (problem) {
      setProgress(null);
      setError(fileProblemMessage(problem));
      return;
    }
    setProgress(0);
    try {
      const book = await backend.uploadPdf(f, (p) => setProgress(p.total ? Math.round((p.loaded / p.total) * 100) : 0));
      setProgress(100);
      setDone(`“${book.title}” is uploaded and converting. It appears in your library below.`);
      onUploaded(book);
    } catch (err) {
      setError(uploadErrorText(err));
    }
  }

  function onDrop(e: DragEvent) {
    e.preventDefault();
    setDragging(false);
    const f = e.dataTransfer.files?.[0];
    if (f && !busy) void start(f);
  }

  return (
    <section aria-labelledby="upload-title" className="rounded-lg border border-slate-200 bg-white p-5 shadow-sm">
      <div className="flex items-start gap-3">
        <div className="grow">
          <h2 id="upload-title" className="text-lg font-bold text-slate-900">
            Upload a PDF
          </h2>
          <p className="text-sm text-slate-600">
            We convert it into a web book you can edit. PDF only, up to {MAX_PDF_LABEL}. Only upload books you have the
            right to publish.
          </p>
        </div>
        {onClose && (
          <button type="button" className={btn.ghost} onClick={onClose} disabled={busy}>
            Close
          </button>
        )}
      </div>

      <div
        onDragOver={(e) => {
          e.preventDefault();
          if (!busy) setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        data-testid="dropzone"
        className={cx(
          'mt-4 flex flex-col items-center gap-2 rounded-lg border-2 border-dashed px-4 py-8 text-center',
          dragging ? 'border-indigo-600 bg-indigo-50' : 'border-slate-300',
        )}
      >
        <p className="font-semibold text-slate-900">Drag a PDF here</p>
        <p className="text-sm text-slate-600">or</p>
        <label className={cx(btn.primary, 'cursor-pointer has-[:focus-visible]:outline-3 has-[:focus-visible]:outline-indigo-600', busy && 'pointer-events-none opacity-60')}>
          Choose a PDF file
          <input
            ref={inputRef}
            type="file"
            accept="application/pdf,.pdf"
            className="sr-only"
            disabled={busy}
            onChange={(e) => {
              const f = e.target.files?.[0];
              e.target.value = '';
              if (f) void start(f);
            }}
          />
        </label>
      </div>

      {file && (
        <div className="mt-4 space-y-2">
          <p className="break-all font-semibold text-slate-900">
            {file.name} <span className="font-normal text-slate-600">({formatSize(file.size)})</span>
          </p>
          {progress !== null && !error && (
            <div className="space-y-1">
              <progress className="h-2 w-full accent-indigo-700" max={100} value={progress} aria-label="Upload progress" />
              <p role="status" className="text-sm text-slate-700">
                {done ?? `Uploading… ${progress}%`}
              </p>
            </div>
          )}
        </div>
      )}
      {error && <Alert className="mt-4">{error}</Alert>}
    </section>
  );
}
