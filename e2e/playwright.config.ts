import { existsSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig, devices } from '@playwright/test';

const here = dirname(fileURLToPath(import.meta.url));

// One id per run, shared by every worker process (a failed test restarts the
// worker): specs that build on earlier steps find their data by it.
process.env.E2E_RUN_ID ??= `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
const repoRoot = resolve(here, '..');

/** Where the editor runs. `./dev e2e` and CI start it themselves when E2E_START_EDITOR=1. */
const editorUrl = process.env.EDITOR_URL ?? 'http://127.0.0.1:5173';
const startEditor =
  process.env.E2E_START_EDITOR === '1' && existsSync(resolve(repoRoot, 'editor/package.json'));

/**
 * The hosted reader (/b/<slug>/). With E2E_START_READER=1 Playwright runs
 * `astro preview` of the hosted build (workerd), which must already be built
 * with the local stack's PUBLIC_SUPABASE_URL / PUBLIC_SUPABASE_ANON_KEY
 * (`npm run -w reader build:hosted`; CI's e2e job does this).
 */
const readerUrl = (process.env.READER_URL ?? 'http://127.0.0.1:4321').replace(/\/+$/, '');
const startReader = process.env.E2E_START_READER === '1';

export default defineConfig({
  testDir: './specs',
  // Conversion runs the real parser through ./dev worker: allow for it.
  timeout: 120_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [['github'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL: editorUrl,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: [
    ...(startEditor
      ? [
          {
            command: 'npm run -w editor dev -- --host 127.0.0.1 --port 5173 --strictPort',
            cwd: repoRoot,
            url: editorUrl,
            reuseExistingServer: !process.env.CI,
            timeout: 120_000,
            // editor/src/config.ts. Parse mode 'local' makes uploads call
            // request_parse() so ./dev worker converts them (the trigger-parser
            // function has no GitHub token locally).
            env: {
              VITE_SUPABASE_URL: process.env.SUPABASE_URL ?? '',
              VITE_SUPABASE_ANON_KEY: process.env.SUPABASE_ANON_KEY ?? '',
              VITE_CODEX_PARSE_MODE: 'local',
              VITE_READER_URL: readerUrl,
            },
          },
        ]
      : []),
    ...(startReader
      ? [
          {
            command: `npm run -w reader preview -- --host ${new URL(readerUrl).hostname} --port ${new URL(readerUrl).port || '4321'}`,
            cwd: repoRoot,
            url: `${readerUrl}/robots.txt`,
            reuseExistingServer: !process.env.CI,
            timeout: 120_000,
            // `astro preview` serves the hosted Worker only with the target set.
            env: { CODEX_READER_TARGET: 'cloudflare' },
          },
        ]
      : []),
  ],
});
