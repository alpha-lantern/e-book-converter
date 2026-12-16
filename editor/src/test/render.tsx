import { render } from '@testing-library/react';
import type { ReactElement } from 'react';
import { MemoryRouter } from 'react-router';
import { AppRoutes } from '../app/App';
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

export function renderApp(path: string, backend: MockBackend = testBackend({ signedIn: true })) {
  const utils = render(
    <BackendProvider backend={backend} isMock>
      <AuthProvider>
        <MemoryRouter initialEntries={[path]}>
          <AppRoutes />
        </MemoryRouter>
      </AuthProvider>
    </BackendProvider>,
  );
  return { ...utils, backend };
}

export function renderWith(ui: ReactElement, backend: MockBackend) {
  return render(
    <BackendProvider backend={backend} isMock>
      <AuthProvider>
        <MemoryRouter>{ui}</MemoryRouter>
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
