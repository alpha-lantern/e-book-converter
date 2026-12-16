/**
 * Small password-strength check (no dependency). zxcvbn-ts would add ~400 kB
 * of dictionaries for a sign-up form; this covers the cases that matter here
 * (NIST SP 800-63B style: length, no common or account-derived passwords, no
 * trivial patterns) and Supabase Auth still enforces its own server-side
 * minimum. Swap in zxcvbn-ts later if abuse data shows the need.
 */
export const MIN_PASSWORD_LENGTH = 10;
export const MAX_PASSWORD_LENGTH = 72; // bcrypt (Supabase Auth) ignores bytes beyond 72

const COMMON = [
  'password', 'passw0rd', 'qwerty', 'qwertyuiop', 'asdfgh', 'zxcvbn', 'letmein', 'welcome', 'iloveyou',
  'admin', 'monkey', 'dragon', 'football', 'baseball', 'sunshine', 'princess', 'abc123', 'trustno1',
  'master', 'superman', 'starwars', 'whatever', 'shadow', 'michael', 'jennifer', 'hello', 'freedom',
  'codex', 'ebook', 'changeme', 'secret', 'login', 'summer', 'winter', 'spring', 'autumn',
];

export type StrengthLabel = 'Too weak' | 'Weak' | 'Fair' | 'Good' | 'Strong';

export interface PasswordCheck {
  /** Acceptable for sign-up / reset. */
  ok: boolean;
  /** 0-4, for the meter. */
  score: 0 | 1 | 2 | 3 | 4;
  label: StrengthLabel;
  /** Plain-language problems, empty when ok. */
  problems: string[];
}

const LABELS: StrengthLabel[] = ['Too weak', 'Weak', 'Fair', 'Good', 'Strong'];

function isSequential(s: string): boolean {
  if (s.length < 4) return false;
  let up = 0;
  let down = 0;
  for (let i = 1; i < s.length; i++) {
    const d = s.charCodeAt(i) - s.charCodeAt(i - 1);
    if (d === 1) up++;
    if (d === -1) down++;
  }
  return up >= s.length - 2 || down >= s.length - 2;
}

export function checkPassword(password: string, email = ''): PasswordCheck {
  const problems: string[] = [];
  const lower = password.toLowerCase();
  const core = lower.replace(/[^a-z0-9]/g, '');
  const stripped = core.replace(/\d+$/, '').replace(/^\d+/, '');
  const local = email.toLowerCase().split('@')[0]?.replace(/[^a-z0-9]/g, '') ?? '';

  if (password.length < MIN_PASSWORD_LENGTH) problems.push(`Use at least ${MIN_PASSWORD_LENGTH} characters.`);
  if (new TextEncoder().encode(password).length > MAX_PASSWORD_LENGTH) {
    problems.push(`Use at most ${MAX_PASSWORD_LENGTH} characters.`);
  }
  const unique = new Set(lower).size;
  const common =
    COMMON.some((w) => stripped === w || (core.includes(w) && core.length - w.length <= 4)) ||
    /^(\d)\1+$/.test(core) ||
    isSequential(core);
  if (password.length > 0 && (common || unique <= 3)) {
    problems.push('This password is too easy to guess. Avoid common words, repeats and sequences.');
  }
  if (local.length >= 4 && core.includes(local)) problems.push('Do not use your email address in the password.');

  let score = 0;
  if (password.length >= MIN_PASSWORD_LENGTH) score++;
  if (password.length >= 14) score++;
  const classes = [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9]/].filter((r) => r.test(password)).length;
  if (classes >= 2) score++;
  if (classes >= 3 || password.length >= 20) score++;
  if (unique < 6) score = Math.min(score, 2);
  if (problems.length) score = Math.min(score, 1);
  const s = Math.max(0, Math.min(4, score)) as PasswordCheck['score'];
  return { ok: problems.length === 0, score: s, label: LABELS[s], problems };
}
