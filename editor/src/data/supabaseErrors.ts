/**
 * Maps Supabase (PostgREST, Auth, Storage, Functions) errors to BackendError
 * codes. Kept free of supabase-js imports so it is unit-testable.
 */
import { BackendError, type BackendErrorCode } from './backend';

const RPC_CODES = new Set<BackendErrorCode>(['not_found', 'version_conflict', 'invalid_manifest', 'rate_limited']);

interface ErrorLike {
  code?: unknown;
  message?: unknown;
  details?: unknown;
  status?: unknown;
  name?: unknown;
}

const str = (v: unknown) => (typeof v === 'string' ? v : '');

export function isNetworkError(err: unknown): boolean {
  const e = err as ErrorLike | null;
  const msg = str(e?.message);
  return (
    (err instanceof TypeError && /fetch|network/i.test(msg)) ||
    /Failed to fetch|NetworkError|Load failed|fetch failed/i.test(msg) ||
    str(e?.name) === 'FunctionsFetchError' ||
    str(e?.name) === 'AuthRetryableFetchError'
  );
}

/** PostgREST / RPC errors (`{ code, message, details, hint }`). */
export function fromPostgrestError(err: unknown): BackendError {
  if (err instanceof BackendError) return err;
  if (isNetworkError(err)) return new BackendError('network', 'Could not reach the server.');
  const e = (err ?? {}) as ErrorLike;
  const code = str(e.code);
  const message = str(e.message);
  const details = str(e.details) || undefined;
  // save_manifest / restore_version: SQLSTATE P0001, message = the error code.
  if (code === 'P0001' && RPC_CODES.has(message as BackendErrorCode)) {
    return new BackendError(message as BackendErrorCode, message, details);
  }
  switch (code) {
    case 'PT401':
    case 'PGRST301': // JWT expired / invalid
    case 'PGRST303':
      return new BackendError('not_authenticated', 'Your session has ended. Sign in again.');
    case 'PT404':
    case 'PGRST116': // .single() found no row
    case '22P02': // invalid uuid in a filter
      return new BackendError('not_found', 'Not found.');
    case 'PT429':
      return new BackendError('rate_limited', 'Too many requests, try again later.');
    case '42501':
      return new BackendError('not_found', 'Not found or not allowed.');
    default: {
      // Raw server text (constraint, trigger or table names) stays out of the
      // message; it is kept as `cause` for debugging only.
      const out = new BackendError('unknown', 'Unexpected server error.');
      if (message || code) Object.defineProperty(out, 'cause', { value: { code, message }, enumerable: false });
      return out;
    }
  }
}

/** supabase-js AuthError (`{ status, code, message }`). */
export function fromAuthError(err: unknown): BackendError {
  if (err instanceof BackendError) return err;
  if (isNetworkError(err)) return new BackendError('network', 'Could not reach the server.');
  const e = (err ?? {}) as ErrorLike;
  const code = str(e.code);
  const status = typeof e.status === 'number' ? e.status : 0;
  switch (code) {
    case 'invalid_credentials':
      return new BackendError('not_authenticated', 'Invalid email or password.');
    case 'email_not_confirmed':
      return new BackendError('not_authenticated', 'Email not confirmed.', 'Confirm your email address first: open the link we sent you.');
    case 'weak_password':
      return new BackendError('unknown', 'Weak password', 'Choose a stronger password: at least 10 characters that are hard to guess.');
    case 'same_password':
      return new BackendError('unknown', 'Same password', 'Choose a password you have not used for this account.');
    case 'email_address_invalid':
    case 'validation_failed':
      return new BackendError('unknown', 'Invalid email', 'Enter a valid email address.');
    case 'signup_disabled':
      return new BackendError('unknown', 'Sign-up disabled', 'New accounts cannot be created right now.');
    case 'session_not_found':
    case 'session_expired':
    case 'refresh_token_not_found':
      return new BackendError('not_authenticated', 'Your session has ended. Sign in again.');
  }
  if (status === 429 || /rate limit/i.test(str(e.message))) {
    return new BackendError('rate_limited', 'Too many attempts. Wait a minute and try again.');
  }
  if (status === 400 || status === 401 || status === 403) {
    return new BackendError('not_authenticated', str(e.message) || 'Not signed in.');
  }
  return new BackendError('unknown', str(e.message) || 'Unexpected sign-in error.');
}

/** HTTP status from the storage upload or the trigger-parser function. */
export function fromHttpStatus(status: number, what: 'upload' | 'parse'): BackendError {
  if (status === 0) return new BackendError('network', 'Could not reach the server.');
  if (status === 401 || status === 403) return new BackendError('not_authenticated', 'Your session has ended. Sign in again.');
  if (status === 404) return new BackendError('not_found', 'Not found.');
  if (status === 413) return new BackendError('invalid_file', 'too_large', 'This PDF is larger than 50 MB.');
  if (status === 415 || (what === 'upload' && status === 400)) {
    return new BackendError('invalid_file', 'rejected', 'The server did not accept this file. Only PDFs up to 50 MB can be uploaded.');
  }
  if (status === 429) return new BackendError('rate_limited', 'Too many requests, try again later.');
  return new BackendError('unknown', what === 'parse' ? 'The converter could not be started.' : 'The upload failed.');
}
