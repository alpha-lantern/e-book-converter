/** Runtime configuration from Vite env variables and the URL. */
export type ParseMode = 'hosted' | 'local';

export interface AppConfig {
  useMock: boolean;
  supabaseUrl: string | null;
  supabaseAnonKey: string | null;
  parseMode: ParseMode;
}

const MOCK_FLAG_KEY = 'codex.mock';

interface EnvLike {
  VITE_SUPABASE_URL?: string;
  VITE_SUPABASE_ANON_KEY?: string;
  VITE_CODEX_BACKEND?: string;
  VITE_CODEX_PARSE_MODE?: string;
}

/**
 * `?mock=1` switches to the in-memory backend and is remembered for the tab
 * (sessionStorage), so client-side navigation keeps it; `?mock=0` clears it.
 */
export function readConfig(env: EnvLike = import.meta.env as EnvLike, search = window.location.search): AppConfig {
  const param = new URLSearchParams(search).get('mock');
  try {
    if (param === '1') sessionStorage.setItem(MOCK_FLAG_KEY, '1');
    if (param === '0') sessionStorage.removeItem(MOCK_FLAG_KEY);
  } catch {
    // Storage can be unavailable (privacy modes); the URL flag still works.
  }
  let remembered = false;
  try {
    remembered = sessionStorage.getItem(MOCK_FLAG_KEY) === '1';
  } catch {
    remembered = false;
  }
  return {
    useMock: env.VITE_CODEX_BACKEND === 'mock' || param === '1' || (param !== '0' && remembered),
    supabaseUrl: env.VITE_SUPABASE_URL?.trim() || null,
    supabaseAnonKey: env.VITE_SUPABASE_ANON_KEY?.trim() || null,
    parseMode: env.VITE_CODEX_PARSE_MODE === 'local' ? 'local' : 'hosted',
  };
}
