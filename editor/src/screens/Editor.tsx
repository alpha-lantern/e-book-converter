import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router';
import type { CodexManifest } from '@codex/ui/types';
import { useBackend } from '../app/BackendContext';
import { Alert } from '../components/Alert';
import { ConfirmDialog } from '../components/ConfirmDialog';
import { Loading } from '../components/Loading';
import { Canvas } from '../canvas';
import { BackendError, type BookDetails, type LoadedManifest, type SaveResult, type VersionInfo } from '../data/backend';
import { ensureBlockIds } from '../data/manifestRules';
import { BookSettings } from '../editor/BookSettings';
import { Outline } from '../editor/Outline';
import { saveStateText, type SaveState } from '../editor/saveState';
import { VersionMenu } from '../editor/VersionMenu';
import { btn, cx } from '../shared/ui';

type LoadState =
  | { kind: 'loading' }
  | { kind: 'not_found' }
  | { kind: 'not_ready'; book: BookDetails }
  | { kind: 'error'; message: string }
  | { kind: 'ready'; book: BookDetails; loaded: LoadedManifest; versions: VersionInfo[]; loadKey: number };

export function Editor() {
  const { bookId = '' } = useParams();
  const { backend } = useBackend();
  const [state, setState] = useState<LoadState>({ kind: 'loading' });
  const [preview, setPreview] = useState(false);
  const [panel, setPanel] = useState<'outline' | 'settings' | null>(null);
  const [saveState, setSaveState] = useState<SaveState>({ kind: 'idle' });
  const [restoreTarget, setRestoreTarget] = useState<VersionInfo | null>(null);
  const [restoring, setRestoring] = useState(false);
  const [notice, setNotice] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  // The canvas remounts on every (re)load, but not when a save changes the version number.
  const loadCount = useRef(0);

  const load = useCallback(
    async (version?: number) => {
      try {
        const book = await backend.getBook(bookId);
        if (book.currentVersion === null && version === undefined) {
          setState({ kind: 'not_ready', book });
          return;
        }
        const [loaded, versions] = await Promise.all([backend.getManifest(bookId, version), backend.listVersions(bookId)]);
        loadCount.current += 1;
        setState({
          kind: 'ready',
          book,
          loaded: { ...loaded, manifest: ensureBlockIds(loaded.manifest) },
          versions,
          loadKey: loadCount.current,
        });
      } catch (err) {
        if (err instanceof BackendError && err.code === 'not_found') setState({ kind: 'not_found' });
        else setState({ kind: 'error', message: 'This book could not be opened. Check your connection and try again.' });
      }
    },
    [backend, bookId],
  );

  useEffect(() => {
    setState({ kind: 'loading' });
    void load();
  }, [load]);

  useEffect(() => {
    if (state.kind === 'ready') document.title = `${state.book.title} · Codex editor`;
    else if (state.kind === 'not_found') document.title = 'Book not found · Codex';
  }, [state]);

  const onSaved = useCallback((result: SaveResult, manifest: CodexManifest) => {
    setState((s) =>
      s.kind === 'ready'
        ? { ...s, loaded: { ...s.loaded, version: result.version, revision: result.revision, manifest } }
        : s,
    );
    // A save may create a new version; refresh the menu quietly.
    backend
      .listVersions(bookId)
      .then((versions) => setState((s) => (s.kind === 'ready' ? { ...s, versions } : s)))
      .catch(() => undefined);
  }, [backend, bookId]);

  async function restore() {
    if (state.kind !== 'ready' || !restoreTarget) return;
    setRestoring(true);
    try {
      const result = await backend.restoreVersion(bookId, restoreTarget.version, state.loaded.revision);
      await load(result.version);
      setSaveState({ kind: 'idle' });
      setNotice({ tone: 'success', text: `Version ${restoreTarget.version} was restored as version ${result.version}.` });
      titleRef.current?.focus();
    } catch (err) {
      const conflict = err instanceof BackendError && err.code === 'version_conflict';
      setNotice({
        tone: 'error',
        text: conflict
          ? 'This book was changed in another tab or window. Reload the page to get the latest version, then try again.'
          : 'The version could not be restored. Try again.',
      });
    } finally {
      setRestoring(false);
      setRestoreTarget(null);
    }
  }

  if (state.kind === 'loading') return <Loading label="Opening the book" />;
  if (state.kind === 'not_found' || state.kind === 'error' || state.kind === 'not_ready') {
    const heading =
      state.kind === 'not_found' ? 'Book not found' : state.kind === 'not_ready' ? `“${state.book.title}” is not ready yet` : 'Something went wrong';
    const body =
      state.kind === 'not_found'
        ? 'This book does not exist, or it belongs to another account.'
        : state.kind === 'not_ready'
          ? 'It is still converting, or its conversion failed. Check its status in your library.'
          : state.message;
    return (
      <div className="mx-auto max-w-xl px-4 py-12">
        <h1 className="text-2xl font-bold text-slate-900">{heading}</h1>
        <p className="mt-2 text-slate-700">{body}</p>
        <Link to="/" className={cx(btn.primary, 'mt-6')}>
          Back to your books
        </Link>
      </div>
    );
  }

  const { book, loaded, versions, loadKey } = state;
  const blocks = loaded.manifest.blocks ?? [];
  const saveText = saveStateText(saveState);

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="sticky top-0 z-20 flex flex-wrap items-center gap-2 border-b border-slate-200 bg-white px-3 py-2">
        <Link to="/" className={btn.ghost} aria-label="Back to your books">
          <span aria-hidden="true">←</span>
          <span className="hidden sm:inline">Library</span>
        </Link>
        <h1 ref={titleRef} tabIndex={-1} className="min-w-0 max-w-[40ch] truncate text-base font-bold text-slate-900 focus:outline-none sm:text-lg">
          {book.title}
        </h1>
        {!preview && <VersionMenu versions={versions} current={loaded.version} onRestore={setRestoreTarget} />}
        <span
          role="status"
          data-testid="save-state"
          className={cx('text-sm', saveState.kind === 'error' ? 'font-semibold text-red-800' : 'text-slate-700')}
        >
          {saveText}
        </span>
        <span className="grow" />
        <button type="button" className={btn.secondary} aria-pressed={preview} onClick={() => setPreview((v) => !v)}>
          {preview ? 'Back to editing' : 'Preview'}
        </button>
        {!preview && (
          <>
            <button
              type="button"
              className={cx(btn.secondary, 'lg:hidden')}
              aria-expanded={panel === 'outline'}
              aria-controls="editor-outline"
              onClick={() => setPanel((p) => (p === 'outline' ? null : 'outline'))}
            >
              Outline
            </button>
            <button
              type="button"
              className={cx(btn.secondary, 'lg:hidden')}
              aria-expanded={panel === 'settings'}
              aria-controls="editor-settings"
              onClick={() => setPanel((p) => (p === 'settings' ? null : 'settings'))}
            >
              Book settings
            </button>
          </>
        )}
      </div>

      {notice && (
        <div className="px-3 pt-3">
          <Alert tone={notice.tone}>{notice.text}</Alert>
        </div>
      )}

      <div className={cx('grid min-h-0 flex-1 grid-cols-1', !preview && 'lg:grid-cols-[16rem_minmax(0,1fr)_22rem]')}>
        {!preview && (
          <aside
            id="editor-outline"
            aria-label="Outline panel"
            className={cx('border-b border-slate-200 bg-slate-50 p-3 lg:block lg:border-r lg:border-b-0', panel === 'outline' ? 'block' : 'hidden')}
          >
            <Outline blocks={blocks} onNavigate={() => setPanel(null)} />
          </aside>
        )}
        <div className={cx('min-w-0 bg-white', preview && 'mx-auto w-full max-w-4xl')}>
          <Canvas
            key={loadKey}
            backend={backend}
            bookId={bookId}
            loaded={loaded}
            preview={preview}
            onSaveState={setSaveState}
            onSaved={onSaved}
            onReload={() => {
              setSaveState({ kind: 'idle' });
              void load();
            }}
          />
        </div>
        {!preview && (
          <aside
            id="editor-settings"
            aria-label="Book settings"
            className={cx('order-first border-b border-slate-200 bg-slate-50 p-4 lg:order-none lg:block lg:border-b-0 lg:border-l lg:border-t-0', panel === 'settings' ? 'block' : 'hidden')}
          >
            <BookSettings
              key={book.id}
              backend={backend}
              book={book}
              onBookChange={(b) => setState((s) => (s.kind === 'ready' ? { ...s, book: b } : s))}
            />
          </aside>
        )}
      </div>

      <ConfirmDialog
        open={restoreTarget !== null}
        title={`Restore version ${restoreTarget?.version ?? ''}?`}
        confirmLabel="Restore"
        busy={restoring}
        onCancel={() => setRestoreTarget(null)}
        onConfirm={restore}
      >
        <p>
          Codex copies version {restoreTarget?.version} into a new version and opens it. Version {loaded.version} stays in
          the history, so you can switch back.
        </p>
      </ConfirmDialog>
    </div>
  );
}
