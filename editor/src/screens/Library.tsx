import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router';
import { useBackend } from '../app/BackendContext';
import { Alert } from '../components/Alert';
import { ConfirmDialog } from '../components/ConfirmDialog';
import { Loading } from '../components/Loading';
import { BackendError, type BookSummary } from '../data/backend';
import { friendlyFailure } from '../data/messages';
import { btn, cx } from '../shared/ui';
import { UploadPanel } from './UploadPanel';

const STATUS_LABEL: Record<BookSummary['status'], string> = {
  processing: 'Converting',
  completed: 'Ready',
  failed: 'Failed',
};

const STATUS_CLASS: Record<BookSummary['status'], string> = {
  processing: 'bg-amber-100 text-amber-900',
  completed: 'bg-green-100 text-green-900',
  failed: 'bg-red-100 text-red-900',
};

function actionErrorText(err: unknown, action: 'delete' | 'reconvert'): string {
  if (err instanceof BackendError) {
    if (err.detail) return err.detail;
    if (err.code === 'rate_limited') return 'This book was converted very recently, or you reached today’s limit. Try again in a few minutes.';
    if (err.code === 'not_found') return 'This book no longer exists. Refresh the page.';
    if (err.code === 'network') return 'Could not reach Codex. Check your connection and try again.';
  }
  return action === 'delete' ? 'The book could not be deleted. Try again.' : 'The conversion could not be started. Try again.';
}

const formatDate = (iso: string) => new Date(iso).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });

export function Library() {
  const { backend } = useBackend();
  const location = useLocation();
  const [books, setBooks] = useState<BookSummary[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [showUpload, setShowUpload] = useState(false);
  const [announce, setAnnounce] = useState('');
  const [notice, setNotice] = useState<string | null>((location.state as { notice?: string } | null)?.notice ?? null);
  const [pending, setPending] = useState<{ kind: 'delete' | 'reconvert'; book: BookSummary } | null>(null);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);

  const load = useCallback(async () => {
    try {
      setBooks(await backend.listBooks());
      setLoadError(null);
    } catch {
      setLoadError('Your books could not be loaded. Check your connection and try again.');
    }
  }, [backend]);

  useEffect(() => {
    document.title = 'Your books · Codex';
    void load();
  }, [load]);

  useEffect(
    () =>
      backend.subscribeBooks((update) => {
        setBooks((list) => {
          if (!list) return list;
          const prev = list.find((b) => b.id === update.id);
          if (prev && prev.status !== update.status) {
            setAnnounce(
              update.status === 'completed'
                ? `“${update.title}” is ready.`
                : update.status === 'failed'
                  ? `“${update.title}” could not be converted.`
                  : `“${update.title}” is converting.`,
            );
          }
          return prev ? list.map((b) => (b.id === update.id ? update : b)) : [update, ...list];
        });
      }),
    [backend],
  );

  function onUploaded(book: BookSummary) {
    setBooks((list) => (list ? [book, ...list.filter((b) => b.id !== book.id)] : [book]));
  }

  async function confirmAction() {
    if (!pending) return;
    setBusy(true);
    setActionError(null);
    const { kind, book } = pending;
    try {
      if (kind === 'delete') {
        await backend.deleteBook(book.id);
        setBooks((list) => list?.filter((b) => b.id !== book.id) ?? list);
        setNotice(`“${book.title}” was deleted.`);
        headingRef.current?.focus();
      } else {
        await backend.requestParse(book.id);
        setBooks((list) =>
          list?.map((b) => (b.id === book.id ? { ...b, status: 'processing', statusDetail: 'Queued', errorMessage: null } : b)) ?? list,
        );
        setNotice(`“${book.title}” is converting again.`);
      }
      setPending(null);
    } catch (err) {
      setActionError(actionErrorText(err, kind));
      setPending(null);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-6 sm:py-8">
      <div className="flex flex-wrap items-center gap-3">
        <h1 ref={headingRef} tabIndex={-1} className="grow text-2xl font-bold text-slate-900 focus:outline-none">
          Your books
        </h1>
        <button type="button" className={btn.primary} aria-expanded={showUpload} aria-controls="upload-area" onClick={() => setShowUpload((v) => !v)}>
          Upload PDF
        </button>
      </div>

      <div id="upload-area" className={cx(showUpload && 'mt-4')}>
        {showUpload && <UploadPanel onUploaded={onUploaded} onClose={() => setShowUpload(false)} />}
      </div>

      <p className="sr-only" role="status" aria-live="polite">
        {announce}
      </p>
      {notice && (
        <Alert tone="success" className="mt-4">
          {notice}
        </Alert>
      )}
      {actionError && <Alert className="mt-4">{actionError}</Alert>}
      {loadError && (
        <Alert className="mt-4">
          {loadError}{' '}
          <button type="button" className={btn.link} onClick={() => void load()}>
            Retry
          </button>
        </Alert>
      )}

      {!books && !loadError && <Loading label="Loading your books" />}
      {books && books.length === 0 && (
        <div className="mt-8 rounded-lg border border-dashed border-slate-300 p-8 text-center">
          <p className="font-semibold text-slate-900">No books yet.</p>
          <p className="mt-1 text-slate-600">Upload a PDF to turn it into a web book you can edit.</p>
        </div>
      )}
      {books && books.length > 0 && (
        <ul className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-3" aria-label="Books">
          {books.map((book) => (
            <BookCard
              key={book.id}
              book={book}
              onDelete={() => setPending({ kind: 'delete', book })}
              onReconvert={() => setPending({ kind: 'reconvert', book })}
            />
          ))}
        </ul>
      )}

      <ConfirmDialog
        open={pending?.kind === 'delete'}
        title={`Delete “${pending?.book.title ?? ''}”?`}
        confirmLabel="Delete book"
        tone="danger"
        busy={busy}
        onCancel={() => setPending(null)}
        onConfirm={confirmAction}
      >
        <p>The book, all its versions, its images and its original PDF are removed. This cannot be undone.</p>
      </ConfirmDialog>
      <ConfirmDialog
        open={pending?.kind === 'reconvert'}
        title={`Convert “${pending?.book.title ?? ''}” again?`}
        confirmLabel="Convert again"
        busy={busy}
        onCancel={() => setPending(null)}
        onConfirm={confirmAction}
      >
        <p>Codex runs the converter on the original PDF again and saves the result as a new version.</p>
        <p>
          Your edits are <strong>not merged</strong> into it. Your edited versions stay in the version history, so you can
          switch back to them from the editor’s version menu.
        </p>
      </ConfirmDialog>
    </div>
  );
}

function BookCard({ book, onDelete, onReconvert }: { book: BookSummary; onDelete(): void; onReconvert(): void }) {
  const canOpen = book.currentVersion !== null || book.status === 'completed';
  const titleId = `book-${book.id}-title`;
  return (
    <li className="flex flex-col rounded-lg border border-slate-200 bg-white p-4 shadow-sm" aria-labelledby={titleId}>
      <CardCover url={book.coverUrl} />
      <div className="mt-3 flex items-start gap-2">
        <h2 id={titleId} className="grow break-words text-base font-bold text-slate-900">
          {book.title}
        </h2>
        <span className={cx('shrink-0 rounded-full px-2 py-0.5 text-xs font-semibold', STATUS_CLASS[book.status])}>
          {STATUS_LABEL[book.status]}
        </span>
      </div>
      <p className="mt-1 text-sm text-slate-600">
        Updated {formatDate(book.updatedAt)}
        {book.isPublished && <span className="font-semibold text-indigo-800"> · Published</span>}
      </p>
      {book.status === 'processing' && (
        <p className="mt-2 flex items-center gap-2 text-sm text-slate-800">
          <span aria-hidden="true" className="size-3 animate-spin rounded-full border-2 border-slate-300 border-t-amber-600 motion-reduce:animate-none" />
          {book.statusDetail ?? 'Waiting to start'}
        </p>
      )}
      {book.status === 'failed' && <p className="mt-2 text-sm text-red-900">{friendlyFailure(book.errorMessage)}</p>}
      <div className="mt-auto flex flex-wrap gap-2 pt-4">
        {canOpen && (
          <Link to={`/books/${book.id}`} className={btn.primary} aria-describedby={titleId}>
            Open
          </Link>
        )}
        {book.status !== 'processing' && (
          <button type="button" className={btn.secondary} onClick={onReconvert} aria-describedby={titleId}>
            {book.status === 'failed' ? 'Try again' : 'Convert again'}
          </button>
        )}
        <button type="button" className={cx(btn.ghost, 'text-red-800')} onClick={onDelete} aria-describedby={titleId}>
          Delete
        </button>
      </div>
    </li>
  );
}

/** The book's cover, else a neutral placeholder. Decorative: the title is next to it. */
function CardCover({ url }: { url: string | null }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [url]);
  if (url && !failed) {
    return (
      <img
        src={url}
        alt=""
        loading="lazy"
        data-testid="book-cover"
        onError={() => setFailed(true)}
        className="h-48 w-full rounded border border-slate-200 bg-slate-50 object-contain"
      />
    );
  }
  return (
    <div
      aria-hidden="true"
      data-testid="book-cover-placeholder"
      className="flex h-48 w-full items-center justify-center rounded border border-dashed border-slate-300 bg-slate-100"
    >
      <svg viewBox="0 0 24 24" className="size-10 text-slate-400" fill="none" stroke="currentColor" strokeWidth="1.5">
        <path d="M4 5.5A1.5 1.5 0 0 1 5.5 4H18v16H5.5A1.5 1.5 0 0 1 4 18.5v-13Z" />
        <path d="M8 4v16" />
      </svg>
    </div>
  );
}
