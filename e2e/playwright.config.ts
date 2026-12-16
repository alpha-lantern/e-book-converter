import { existsSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig, devices } from '@playwright/test';

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(here, '..');

/** Where the editor runs. `./dev e2e` and CI start it themselves when E2E_START_EDITOR=1. */
const editorUrl = process.env.EDITOR_URL ?? 'http://127.0.0.1:5173';
const startEditor =
  process.env.E2E_START_EDITOR === '1' && existsSync(resolve(repoRoot, 'editor/package.json'));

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
  webServer: startEditor
    ? {
        command: 'npm run -w editor dev -- --host 127.0.0.1 --port 5173 --strictPort',
        cwd: repoRoot,
        url: editorUrl,
        reuseExistingServer: !process.env.CI,
        timeout: 120_000,
        // ASSUMPTION: the editor reads these Vite variables (agent C owns the names).
        env: {
          VITE_SUPABASE_URL: process.env.SUPABASE_URL ?? '',
          VITE_SUPABASE_ANON_KEY: process.env.SUPABASE_ANON_KEY ?? '',
        },
      }
    : undefined,
});
