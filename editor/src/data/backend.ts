/**
 * The editor's only door to the backend. UI code depends on this interface,
 * never on Supabase directly, so the canvas and screens can run against the
 * in-memory mock (mock.ts) and the real implementation (supabase.ts)
 * interchangeably. Contract: docs/phase-2/CONTRACTS.md, section 4.
 *
 * Owned by the orchestrator: change it there first.
 */
import type { CodexManifest } from '@codex/ui/types';

export type BookStatus = 'processing' | 'completed' | 'failed';

export interface BookSummary {
  id: string;
  title: string;
  slug: string;
  status: BookStatus;
  /** Worker progress text while processing, e.g. "Running OCR". */
  statusDetail: string | null;
  /** Parser error or warning summary when status is 'failed'. Safe to show. */
  errorMessage: string | null;
  isPublished: boolean;
  currentVersion: number | null;
  updatedAt: string; // ISO timestamp
}

export interface BookDetails extends BookSummary {
  description: string | null;
  author: string | null;
  seoTitle: string | null;
  seoDescription: string | null;
  seoTags: string[];
  /** Per-book AI enhancer consent; off by default (CONTRACTS section 3). */
  enhancerConsent: boolean;
}

export type EditableBookFields = Partial<
  Pick<
    BookDetails,
    'title' | 'description' | 'author' | 'seoTitle' | 'seoDescription' | 'seoTags' | 'enhancerConsent'
  >
>;

export type VersionSource = 'parse' | 'edit' | 'revert';

export interface VersionInfo {
  version: number;
  source: VersionSource;
  baseVersion: number | null;
  createdAt: string;
  updatedAt: string;
  isCurrent: boolean;
}

export interface LoadedManifest {
  version: number;
  /** Concurrency token: pass back unchanged to saveManifest/restoreVersion. */
  revision: number;
  /** Storage folder for this version's images (resolveImageUrls uses it). */
  assetPrefix: string;
  manifest: CodexManifest;
}

export interface SaveResult {
  version: number;
  revision: number;
}

/** Errors every implementation throws with these codes. */
export type BackendErrorCode =
  | 'not_found'
  | 'version_conflict'
  | 'invalid_manifest'
  | 'rate_limited'
  | 'invalid_file'
  | 'not_authenticated'
  | 'network'
  | 'unknown';

export class BackendError extends Error {
  constructor(
    public readonly code: BackendErrorCode,
    message?: string,
    /** Human-readable detail safe to show (e.g. which block failed validation). */
    public readonly detail?: string,
  ) {
    super(message ?? code);
    this.name = 'BackendError';
  }
}

export interface Session {
  userId: string;
  email: string;
}

export interface AuthApi {
  getSession(): Promise<Session | null>;
  onSessionChange(cb: (session: Session | null) => void): () => void;
  signIn(email: string, password: string): Promise<Session>;
  /**
   * Open sign-up (CONTRACTS section 6). Resolves with 'confirm_email' when
   * Supabase requires email confirmation before the first sign-in.
   */
  signUp(email: string, password: string): Promise<'confirm_email' | Session>;
  signOut(): Promise<void>;
  sendPasswordReset(email: string): Promise<void>;
  /** Used on the page a password-reset link lands on. */
  setPassword(newPassword: string): Promise<void>;
}

export interface UploadProgress {
  loaded: number;
  total: number;
}

export interface CodexBackend {
  auth: AuthApi;

  listBooks(): Promise<BookSummary[]>;
  /** Live status updates for the signed-in user's books. Returns unsubscribe. */
  subscribeBooks(cb: (book: BookSummary) => void): () => void;
  getBook(bookId: string): Promise<BookDetails>;
  updateBook(bookId: string, fields: EditableBookFields): Promise<BookDetails>;
  deleteBook(bookId: string): Promise<void>;

  /** Validates (PDF, size), uploads, creates the book and requests a parse. */
  uploadPdf(file: File, onProgress?: (p: UploadProgress) => void): Promise<BookSummary>;
  /** Re-parse: creates a new parse version when done; never merges edits. */
  requestParse(bookId: string): Promise<void>;

  listVersions(bookId: string): Promise<VersionInfo[]>;
  /** Current version when `version` is omitted. */
  getManifest(bookId: string, version?: number): Promise<LoadedManifest>;
  saveManifest(bookId: string, baseRevision: number, manifest: CodexManifest): Promise<SaveResult>;
  restoreVersion(bookId: string, version: number, baseRevision: number): Promise<SaveResult>;

  /** Maps manifest-relative srcs ("assets/x.webp") to short-lived URLs. */
  resolveImageUrls(bookId: string, assetPrefix: string, srcs: string[]): Promise<Record<string, string>>;
}
