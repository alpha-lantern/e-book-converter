import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { createBrowserRouter, RouterProvider } from 'react-router';
import { appRouteObjects } from './app/App';
import { AuthProvider } from './app/AuthContext';
import { BackendProvider } from './app/BackendContext';
import { readConfig } from './config';
import type { CodexBackend } from './data/backend';
import './index.css';

async function createBackend(): Promise<{ backend: CodexBackend; isMock: boolean } | null> {
  const config = readConfig();
  if (config.useMock) {
    const { createMockBackend } = await import('./data/mock');
    return { backend: createMockBackend({ latencyMs: 150 }), isMock: true };
  }
  if (!config.supabaseUrl || !config.supabaseAnonKey) return null;
  const { createSupabaseBackend } = await import('./data/supabase');
  return {
    backend: createSupabaseBackend({ url: config.supabaseUrl, anonKey: config.supabaseAnonKey, parseMode: config.parseMode }),
    isMock: false,
  };
}

const root = createRoot(document.getElementById('root')!);

void createBackend().then((created) => {
  if (!created) {
    root.render(
      <main className="mx-auto max-w-xl px-4 py-12">
        <h1 className="text-2xl font-bold">Codex is not configured</h1>
        <p className="mt-2">
          Set VITE_SUPABASE_URL and VITE_SUPABASE_ANON_KEY (see editor/.env.example), or open the demo with{' '}
          <a className="font-semibold text-indigo-700 underline" href="?mock=1">?mock=1</a>.
        </p>
      </main>,
    );
    return;
  }
  const router = createBrowserRouter(appRouteObjects);
  root.render(
    <StrictMode>
      <BackendProvider backend={created.backend} isMock={created.isMock}>
        <AuthProvider>
          <RouterProvider router={router} />
        </AuthProvider>
      </BackendProvider>
    </StrictMode>,
  );
});
