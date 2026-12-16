/**
 * Debounced autosave through CodexBackend.saveManifest with the revision
 * token. Never overwrites a newer server copy: a version_conflict stops saving
 * until the user reloads. Network problems and rate limits retry with backoff;
 * an invalid manifest waits for the next change.
 */
import type { CodexBlock, CodexManifest } from '@codex/ui/types';
import { BackendError, type SaveResult } from '../data/backend';
import { findManifestProblem } from '../data/manifestRules';

export type AutosaveStatus =
  | { kind: 'idle' }
  | { kind: 'unsaved' }
  | { kind: 'saving' }
  | { kind: 'saved'; at: Date }
  /** Client check or server validation failed; saving resumes on the next change. */
  | { kind: 'invalid'; message: string }
  /** Someone saved this book elsewhere. Saving stops; the user must reload. */
  | { kind: 'conflict' }
  | { kind: 'retrying'; reason: 'rate_limited' | 'network'; retryInMs: number }
  /** Saving stopped (signed out, book gone). */
  | { kind: 'failed'; message: string };

export interface AutosaveConfig {
  revision: number;
  delayMs: number;
  build(blocks: CodexBlock[]): CodexManifest;
  save(baseRevision: number, manifest: CodexManifest): Promise<SaveResult>;
  onStatus(status: AutosaveStatus): void;
  onSaved(result: SaveResult, manifest: CodexManifest): void;
  /** Backoff base delays (ms); tests shorten them. */
  networkRetryMs?: number;
  rateLimitRetryMs?: number;
}

const MAX_NETWORK_RETRY_MS = 30_000;
const MAX_RATE_RETRY_MS = 60_000;

export class Autosaver {
  private revision: number;
  private latest: CodexBlock[] | null = null;
  private saved: CodexBlock[] | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private inFlight: Promise<void> | null = null;
  private again = false;
  private attempt = 0;
  private status: AutosaveStatus = { kind: 'idle' };
  private disposed = false;

  constructor(private readonly cfg: AutosaveConfig, initial: CodexBlock[]) {
    this.revision = cfg.revision;
    this.latest = initial;
    this.saved = initial;
  }

  get currentStatus() {
    return this.status;
  }

  get baseRevision() {
    return this.revision;
  }

  hasUnsavedChanges() {
    return this.latest !== this.saved;
  }

  /** Call with the new blocks after every change. */
  change(blocks: CodexBlock[]) {
    if (this.disposed || blocks === this.latest) return;
    this.latest = blocks;
    const k = this.status.kind;
    if (k === 'conflict' || k === 'failed' || k === 'retrying') return; // keep the message; nothing is sent
    if (blocks === this.saved) {
      this.clearTimer();
      this.set({ kind: 'saved', at: new Date() });
      return;
    }
    this.set({ kind: 'unsaved' });
    this.schedule(this.cfg.delayMs);
  }

  /** Saves now (also used before leaving the page). */
  flush(): Promise<void> {
    this.clearTimer();
    if (this.disposed) return Promise.resolve();
    if (this.inFlight) {
      this.again = true;
      return this.inFlight;
    }
    const k = this.status.kind;
    if (k === 'conflict' || k === 'failed') return Promise.resolve();
    const blocks = this.latest;
    if (!blocks || blocks === this.saved) return Promise.resolve();

    const manifest = this.cfg.build(blocks);
    const problem = findManifestProblem(manifest);
    if (problem) {
      this.set({ kind: 'invalid', message: problem });
      return Promise.resolve();
    }

    this.set({ kind: 'saving' });
    this.inFlight = this.cfg
      .save(this.revision, manifest)
      .then(
        (result) => {
          if (this.disposed) return;
          this.revision = result.revision;
          this.saved = blocks;
          this.attempt = 0;
          this.cfg.onSaved(result, manifest);
          if (this.latest !== blocks) {
            this.set({ kind: 'unsaved' });
            this.schedule(this.cfg.delayMs);
          } else {
            this.set({ kind: 'saved', at: new Date() });
          }
        },
        (err: unknown) => {
          if (!this.disposed) this.fail(err);
        },
      )
      .finally(() => {
        this.inFlight = null;
        if (this.again && !this.disposed) {
          this.again = false;
          const k2 = this.status.kind;
          if (k2 === 'unsaved' || k2 === 'saved' || k2 === 'invalid') void this.flush();
        }
      });
    return this.inFlight;
  }

  /**
   * Saves everything pending and waits for it, including a follow-up save
   * for changes made while a save was in flight. Resolves true when the
   * server has the latest blocks, false when they could not be saved
   * (conflict, invalid, signed out, offline...). Used before restoring a
   * version or leaving the editor, so pending keystrokes are never dropped.
   */
  async settle(): Promise<boolean> {
    // Each round either finishes a save or stops; the bound only guards
    // against a user who keeps typing while we wait.
    for (let round = 0; round < 10; round++) {
      if (this.disposed) return !this.hasUnsavedChanges();
      if (this.inFlight) {
        await this.inFlight;
        continue;
      }
      if (!this.hasUnsavedChanges()) return true;
      const k = this.status.kind;
      if (k === 'conflict' || k === 'failed') return false;
      await this.flush();
      if (this.inFlight) continue;
      // flush() changed the status; read it again (TS keeps the earlier narrowing).
      const after = (this.status as AutosaveStatus).kind;
      if (after === 'retrying' || after === 'invalid' || after === 'conflict' || after === 'failed') return false;
    }
    return !this.hasUnsavedChanges();
  }

  /**
   * Stops saving without sending what is pending. Call when the user chose
   * to discard unsaved changes, so an unmount flush cannot send them later.
   */
  discard() {
    this.latest = this.saved;
    this.dispose();
  }

  /** "Retry now" after a network or rate-limit error. */
  retryNow(): Promise<void> {
    if (this.status.kind !== 'retrying' && this.status.kind !== 'invalid') return Promise.resolve();
    this.set({ kind: 'unsaved' });
    return this.flush();
  }

  dispose() {
    this.disposed = true;
    this.clearTimer();
  }

  private fail(err: unknown) {
    const code = err instanceof BackendError ? err.code : 'network';
    switch (code) {
      case 'version_conflict':
        this.set({ kind: 'conflict' });
        return;
      case 'invalid_manifest': {
        const detail = err instanceof BackendError && err.detail ? err.detail : 'The book could not be saved.';
        this.set({ kind: 'invalid', message: detail });
        return;
      }
      case 'not_authenticated':
        this.set({ kind: 'failed', message: 'You were signed out, so changes are not being saved. Sign in again in another tab, then reload.' });
        return;
      case 'not_found':
        this.set({ kind: 'failed', message: 'This book no longer exists, so changes cannot be saved.' });
        return;
      case 'rate_limited': {
        const base = this.cfg.rateLimitRetryMs ?? 10_000;
        this.retryLater('rate_limited', Math.min(MAX_RATE_RETRY_MS, base * 2 ** this.attempt++));
        return;
      }
      default: {
        const base = this.cfg.networkRetryMs ?? 2_000;
        this.retryLater('network', Math.min(MAX_NETWORK_RETRY_MS, base * 2 ** this.attempt++));
      }
    }
  }

  private retryLater(reason: 'rate_limited' | 'network', ms: number) {
    this.set({ kind: 'retrying', reason, retryInMs: ms });
    this.clearTimer();
    this.timer = setTimeout(() => {
      this.timer = null;
      this.set({ kind: 'unsaved' });
      void this.flush();
    }, ms);
  }

  private schedule(ms: number) {
    this.clearTimer();
    this.timer = setTimeout(() => {
      this.timer = null;
      void this.flush();
    }, ms);
  }

  private clearTimer() {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
  }

  private set(status: AutosaveStatus) {
    this.status = status;
    this.cfg.onStatus(status);
  }
}
