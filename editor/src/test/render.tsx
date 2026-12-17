import { render } from '@testing-library/react';
import type { ReactElement } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { appRouteObjects } from '../app/App';
import { AuthProvider } from '../app/AuthContext';
import { BackendProvider } from '../app/BackendContext';
import { createMockBackend, type MockBackend, type MockOptions } from '../data/mock';

const live = new Set<MockBackend>();
afterEach(() => {
  for (const b of live) b.debug.dispose();
  live.clear();
});

/** Fast mock for UI tests (no automatic seed processing unless asked). */
export function testBackend(opts: MockOptions = {}): MockBackend {
  const b = createMockBackend({ parseStepMs: 20, uploadStepMs: 1, autoProcessSeed: false, ...opts });
  live.add(b);
  return b;
}

/**
 * Renders the whole app in a memory data router (as main.tsx does with the
 * browser one). `path` may be a history stack; the last entry is current.
 * The returned `router` can simulate browser back/forward: router.navigate(-1).
 */
export function renderApp(path: string | string[], backend: MockBackend = testBackend({ signedIn: true })) {
  const entries = Array.isArray(path) ? path : [path];
  const router = createMemoryRouter(appRouteObjects, { initialEntries: entries, initialIndex: entries.length - 1 });
  const utils = render(
    <BackendProvider backend={backend} isMock>
      <AuthProvider>
        <RouterProvider router={router} />
      </AuthProvider>
    </BackendProvider>,
  );
  return { ...utils, backend, router };
}

export function renderWith(ui: ReactElement, backend: MockBackend) {
  return render(
    <BackendProvider backend={backend} isMock>
      <AuthProvider>
        <RouterProvider router={createMemoryRouter([{ path: '*', element: ui }])} />
      </AuthProvider>
    </BackendProvider>,
  );
}

export function pdfFile(name = 'sample-book.pdf', size?: number): File {
  const body = '%PDF-1.7\n% synthetic test file\n';
  const f = new File([body], name, { type: 'application/pdf' });
  if (size !== undefined) Object.defineProperty(f, 'size', { value: size });
  return f;
}
