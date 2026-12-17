import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useBlocker, useNavigate, useParams } from 'react-router';
import type { CodexManifest } from '@codex/ui/types';
import { useBackend } from '../app/BackendContext';
import { useLeaveCheck } from '../app/LeaveGuard';
import { Alert } from '../components/Alert';
import { ConfirmDialog } from '../components/ConfirmDialog';
import { Loading } from '../components/Loading';
import { Canvas, type CanvasControl } from '../canvas';
import { BackendError, type BookDetails, type LoadedManifest, type SaveResult, type VersionInfo } from '../data/backend';
import { ensureBlockIds } from '../data/manifestRules';
import { BookSettings } from '../editor/BookSettings';
import { Outline } from '../editor/Outline';
import { PublishPanel } from '../editor/PublishPanel';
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
  const [discardPrompt, setDiscardPrompt] = useState<{ reason: 'restore' | 'leave'; resolve(ok: boolean): void } | null>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const canvas = useRef<CanvasControl | null>(null);
  const navigate = useNavigate();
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
    // A save may create a new version; refresh the menu and the publishing
    // status ("Changes not yet published") quietly.
    backend
      .listVersions(bookId)
      .then((versions) => setState((s) => (s.kind === 'ready' ? { ...s, versions } : s)))
      .catch(() => undefined);
    backend
      .getBook(bookId)
      .then((book) => setState((s) => (s.kind === 'ready' ? { ...s, book } : s)))
      .catch(() => undefined);
  }, [backend, bookId]);

  /** Asks whether to drop edits that could not be saved; drops them on yes. */
  const askDiscard = useCallback(async (reason: 'restore' | 'leave', c: CanvasControl): Promise<boolean> => {
    const discard = await new Promise<boolean>((resolve) => setDiscardPrompt({ reason, resolve }));
    setDiscardPrompt(null);
    if (discard) c.discard();
    return discard;
  }, []);

  /**
   * Saves pending edits and waits. When they cannot be saved, asks the user
   * whether to discard them. Resolves true when it is fine to go on.
   */
  const ensureSaved = useCallback(
    async (reason: 'restore' | 'leave'): Promise<boolean> => {
      const c = canvas.current;
      if (!c || (await c.settle()) || !c.hasUnsavedChanges()) return true;
      return askDiscard(reason, c);
    },
    [askDiscard],
  );

  useLeaveCheck(() => ensureSaved('leave'));

  /** Publishing freezes the saved version, so pending edits go in first. */
  const settleForPublish = useCallback(async (): Promise<boolean> => {
    const c = canvas.current;
    if (!c) return true;
    return (await c.settle()) || !c.hasUnsavedChanges();
  }, []);

  // Any other navigation away from this book (browser back/forward, a redirect)
  // waits for the pending save; if it cannot be saved, the user chooses to stay
  // or discard. The in-app links already settled through useLeaveCheck, so they
  // pass straight through (nothing is unsaved by then).
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      currentLocation.pathname !== nextLocation.pathname && !!canvas.current?.hasUnsavedChanges(),
  );
  const blockerRef = useRef(blocker);
  blockerRef.current = blocker;
  useEffect(() => {
    if (blocker.state !== 'blocked') return;
    let active = true;
    void ensureSaved('leave').then((ok) => {
      const b = blockerRef.current;
      if (!active || b.state !== 'blocked') return;
      if (ok) b.proceed();
      else b.reset();
    });
    return () => {
      active = false;
    };
  }, [blocker.state, ensureSaved]);

  async function backToLibrary(e: React.MouseEvent<HTMLAnchorElement>) {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    if (await ensureSaved('leave')) navigate('/');
  }

  async function restore() {
    if (state.kind !== 'ready' || !restoreTarget) return;
    const target = restoreTarget;
    setRestoring(true);
    // Unsaved keystrokes go in first; restoring with a stale revision would
    // fail, and remounting the canvas would drop them.
    const c = canvas.current;
    let discarded = false;
    if (c && !(await c.settle()) && c.hasUnsavedChanges()) {
      setRestoring(false);
      setRestoreTarget(null);
      if (!(await askDiscard('restore', c))) return;
      discarded = true;
      setRestoring(true);
    }
    try {
      const baseRevision = canvas.current?.revision() ?? state.loaded.revision;
      const result = await backend.restoreVersion(bookId, target.version, baseRevision);
      await load(result.version);
      setSaveState({ kind: 'idle' });
      setNotice({ tone: 'success', text: `Version ${target.version} was restored as version ${result.version}.` });
      titleRef.current?.focus();
    } catch (err) {
      // The discarded canvas no longer saves; reopen the current version.
      if (discarded) void load();
      const code = err instanceof BackendError ? err.code : null;
      setNotice({
        tone: 'error',
        text:
          code === 'version_conflict'
            ? 'This book was changed in another tab or window. Reload the page to get the latest version, then try again.'
            : code === 'invalid_manifest'
              ? `Version ${target.version} can’t be restored because it breaks a rule the editor needs${
                  err instanceof BackendError && err.detail ? ` (${err.detail})` : ''
                }. Keep editing the current version instead.`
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
        <Link to="/" onClick={backToLibrary} className={btn.ghost} aria-label="Back to your books">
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
            controlRef={canvas}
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
            <div className="space-y-4">
              <PublishPanel
                key={`publish-${book.id}`}
                backend={backend}
                book={book}
                prepare={settleForPublish}
                onBookChange={(b) => setState((s) => (s.kind === 'ready' ? { ...s, book: b } : s))}
              />
              <BookSettings
                key={book.id}
                backend={backend}
                book={book}
                onBookChange={(b) => setState((s) => (s.kind === 'ready' ? { ...s, book: b } : s))}
              />
            </div>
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

      <ConfirmDialog
        open={discardPrompt !== null}
        title="Your latest changes are not saved"
        tone="danger"
        confirmLabel={discardPrompt?.reason === 'restore' ? 'Discard them and restore' : 'Discard them and leave'}
        onCancel={() => discardPrompt?.resolve(false)}
        onConfirm={() => discardPrompt?.resolve(true)}
      >
        <p>Codex could not save your latest changes. The message on the page says why.</p>
        <p>
          {discardPrompt?.reason === 'restore'
            ? 'If you restore the version now, those changes are lost.'
            : 'If you leave now, those changes are lost.'}{' '}
          Cancel to stay and keep them.
        </p>
      </ConfirmDialog>
    </div>
  );
}
