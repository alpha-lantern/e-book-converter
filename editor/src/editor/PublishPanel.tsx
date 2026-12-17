import { useId, useRef, useState } from 'react';
import { Alert } from '../components/Alert';
import { ConfirmDialog } from '../components/ConfirmDialog';
import { BackendError, type BookDetails, type CodexBackend } from '../data/backend';
import { btn, cx } from '../shared/ui';

/** The hosted reader's origin, e.g. https://read.example.com (docs/phase-3/EDITOR.md). */
export function readerUrl(): string | null {
  const v = (import.meta.env.VITE_READER_URL as string | undefined)?.trim();
  return v ? v.replace(/\/+$/, '') : null;
}

const formatWhen = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });

function errorText(err: unknown, action: 'publish' | 'unpublish'): string {
  if (err instanceof BackendError) {
    switch (err.code) {
      case 'rate_limited':
        return 'You published or unpublished books too often in the last hour. Try again later.';
      case 'invalid_manifest':
        return `The book breaks a rule the reader needs${err.detail ? ` (${err.detail})` : ''}. Fix it in the editor, then try again.`;
      case 'version_conflict':
        return 'The book changed while it was being published. Try again.';
      case 'network':
        return 'Could not reach Codex. Check your connection and try again.';
      case 'not_authenticated':
        return 'Your session has ended. Sign in again, then try again.';
      case 'not_found':
        return 'This book no longer exists. Go back to your library.';
      case 'not_allowed':
        if (err.detail) return err.detail;
        break;
      default:
        break;
    }
  }
  return action === 'publish' ? 'The book could not be published. Try again.' : 'The book could not be unpublished. Try again.';
}

interface Props {
  backend: CodexBackend;
  book: BookDetails;
  onBookChange(book: BookDetails): void;
  /**
   * Saves pending edits before publishing. Resolves false when they could
   * not be saved, and publishing stops.
   */
  prepare?: () => Promise<boolean>;
}

/** Publishing on the book page (docs/phase-3/CONTRACTS.md section 6). */
export function PublishPanel({ backend, book, onBookChange, prepare }: Props) {
  const id = useId();
  const [rights, setRights] = useState(false);
  const [rightsError, setRightsError] = useState<string | null>(null);
  const [busy, setBusy] = useState<'publish' | 'unpublish' | null>(null);
  const [message, setMessage] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  const [confirmUnpublish, setConfirmUnpublish] = useState(false);
  const [copied, setCopied] = useState('');
  const rightsRef = useRef<HTMLInputElement>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);

  const pub = book.publication;
  const origin = readerUrl();
  const link = pub ? (origin ? `${origin}${pub.path}` : pub.path) : null;

  async function refresh() {
    try {
      onBookChange(await backend.getBook(book.id));
    } catch {
      // The action succeeded; the page shows the old state until the next load.
    }
  }

  async function publish() {
    setMessage(null);
    setCopied('');
    if (!rights) {
      setRightsError('Confirm that you have the rights to publish this book.');
      rightsRef.current?.focus();
      return;
    }
    setRightsError(null);
    setBusy('publish');
    try {
      if (prepare && !(await prepare())) {
        setMessage({ tone: 'error', text: 'Your latest changes are not saved yet. Save or discard them, then publish.' });
        return;
      }
      const wasPublished = pub !== null;
      await backend.publish(book.id, { confirmRights: true });
      // The confirmation counts for this publish only.
      setRights(false);
      await refresh();
      setMessage({
        tone: 'success',
        text: wasPublished ? 'The published book was updated.' : 'The book is published. Anyone with the link can read it.',
      });
    } catch (err) {
      setMessage({ tone: 'error', text: errorText(err, 'publish') });
    } finally {
      setBusy(null);
    }
  }

  async function unpublish() {
    setBusy('unpublish');
    setMessage(null);
    setCopied('');
    try {
      await backend.unpublish(book.id);
      await refresh();
      setMessage({ tone: 'success', text: 'The book is no longer published. Its link stops working.' });
      setConfirmUnpublish(false);
      headingRef.current?.focus();
    } catch (err) {
      setConfirmUnpublish(false);
      setMessage({ tone: 'error', text: errorText(err, 'unpublish') });
    } finally {
      setBusy(null);
    }
  }

  async function copyLink() {
    if (!link) return;
    try {
      await navigator.clipboard.writeText(link);
      setCopied(origin ? 'Link copied.' : 'Address copied.');
    } catch {
      setCopied('Could not copy. Select the link and copy it yourself.');
    }
  }

  return (
    <section aria-labelledby={`${id}-h`} className="space-y-3 border-b border-slate-200 pb-4">
      <h2 id={`${id}-h`} ref={headingRef} tabIndex={-1} className="text-base font-bold text-slate-900 focus:outline-none">
        Publishing
      </h2>

      {pub ? (
        <div className="space-y-1 text-sm text-slate-800">
          <p className="font-semibold">Published on {formatWhen(pub.publishedAt)}.</p>
          {pub.isBehind && (
            <p className="font-semibold text-amber-900">
              Changes not yet published.{' '}
              <span className="font-normal text-slate-700">Readers see the version from {formatWhen(pub.publishedAt)} until you update it.</span>
            </p>
          )}
        </div>
      ) : (
        <p className="text-sm text-slate-800">
          <span className="font-semibold">Not published.</span> Only you can see this book.
        </p>
      )}

      {pub && link && (
        <div className="space-y-1.5">
          <p className="break-all text-sm">
            {origin ? (
              <a href={link} target="_blank" rel="noopener noreferrer" className={btn.link}>
                {link}
              </a>
            ) : (
              <code className="rounded bg-slate-100 px-1 py-0.5 text-slate-900">{link}</code>
            )}
          </p>
          {!origin && (
            <p className="text-sm text-slate-600">
              The reader’s address is not set up in this editor (VITE_READER_URL), so only the path is shown. Put the
              reader’s address in front of it to share the book.
            </p>
          )}
          <button type="button" className={btn.secondary} onClick={() => void copyLink()}>
            {origin ? 'Copy link' : 'Copy address'}
          </button>
          <p role="status" className="text-sm text-slate-700">
            {copied}
          </p>
        </div>
      )}

      <div className="space-y-1.5">
        <div className="flex items-start gap-2">
          <input
            ref={rightsRef}
            id={`${id}-rights`}
            type="checkbox"
            className="mt-1 size-4 shrink-0 accent-indigo-700"
            checked={rights}
            aria-invalid={rightsError ? true : undefined}
            aria-describedby={rightsError ? `${id}-rights-err` : undefined}
            onChange={(e) => {
              setRights(e.target.checked);
              if (e.target.checked) setRightsError(null);
            }}
          />
          <label htmlFor={`${id}-rights`} className="text-sm text-slate-900">
            I have the rights to publish this book
          </label>
        </div>
        {rightsError && (
          <p id={`${id}-rights-err`} className="text-sm font-medium text-red-800">
            {rightsError}
          </p>
        )}
      </div>

      <div className="flex flex-wrap gap-2">
        <button type="button" className={btn.primary} disabled={busy !== null} onClick={() => void publish()}>
          {busy === 'publish' ? (pub ? 'Updating…' : 'Publishing…') : pub ? 'Update published book' : 'Publish'}
        </button>
        {pub && (
          <button
            type="button"
            className={cx(btn.ghost, 'text-red-800')}
            disabled={busy !== null}
            onClick={() => setConfirmUnpublish(true)}
          >
            Unpublish
          </button>
        )}
      </div>

      {message && <Alert tone={message.tone}>{message.text}</Alert>}

      <p className="text-sm text-slate-600">Published books are hidden from search engines for now.</p>

      <ConfirmDialog
        open={confirmUnpublish}
        title={`Unpublish “${book.title}”?`}
        confirmLabel="Unpublish"
        tone="danger"
        busy={busy === 'unpublish'}
        onCancel={() => setConfirmUnpublish(false)}
        onConfirm={() => void unpublish()}
      >
        <p>The public copy is removed and its link stops working. Readers who installed the book may keep an offline copy.</p>
        <p>The book stays in your library, and you can publish it again later.</p>
      </ConfirmDialog>
    </section>
  );
}
