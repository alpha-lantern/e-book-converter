/**
 * Browser side of the per-book offline copy: registers /b/<slug>/sw.js and
 * shows "Available offline" once the worker has cached the whole publication.
 */
const COMPLETE_SUFFIX = '__codex-offline-complete';

function show(root: HTMLElement, state: 'saving' | 'ready' | 'failed'): void {
  root.hidden = false;
  for (const el of root.querySelectorAll<HTMLElement>('[data-state]')) el.hidden = el.dataset.state !== state;
}

async function isComplete(cacheName: string, scopeUrl: string): Promise<boolean> {
  if (!('caches' in window) || !(await caches.has(cacheName))) return false;
  const cache = await caches.open(cacheName);
  return Boolean(await cache.match(scopeUrl + COMPLETE_SUFFIX));
}

/** Same-origin JS/CSS and images this page loaded before the worker controlled it. */
function loadedResources(): string[] {
  return performance
    .getEntriesByType('resource')
    .map((entry) => entry.name)
    .filter((name) => /^https?:/.test(name));
}

export async function startOfflineBook(): Promise<void> {
  const root = document.getElementById('codex-offline');
  const help = document.getElementById('codex-offline-help');
  if (!root || !('serviceWorker' in navigator) || !window.isSecureContext) return;
  const { sw, scope, publication } = root.dataset;
  if (!sw || !scope || !publication) return;

  const scopeUrl = new URL(scope, location.origin).href;
  const cacheName = `codex-${publication}`;
  if (help) help.hidden = false;

  if (await isComplete(cacheName, scopeUrl).catch(() => false)) {
    show(root, 'ready');
  } else {
    show(root, 'saving');
  }

  try {
    await navigator.serviceWorker.register(sw, { scope });
    const registration = await navigator.serviceWorker.ready;
    registration.active?.postMessage({ type: 'codex-cache-urls', urls: loadedResources() });
  } catch {
    show(root, 'failed');
    return;
  }

  // The worker caches in the background; check for the finished copy for up to 2 minutes.
  for (let i = 0; i < 60; i++) {
    if (await isComplete(cacheName, scopeUrl).catch(() => false)) {
      show(root, 'ready');
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
  show(root, 'failed');
}
