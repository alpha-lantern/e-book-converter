import { experimental_AstroContainer as AstroContainer } from 'astro/container';
import { getContainerRenderer } from '@astrojs/react/container-renderer';
import { loadRenderers } from 'astro:container';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import fixture from '../fixtures/mock_manifest.json';
import type { CodexManifest } from '../types/codex';
import type { BookLookup } from '../server/bookRequest';
import { ASSET_BASE, PUB_ID, PUBLIC_BASE } from '../server/testData';

const lookup = vi.hoisted(() => ({ result: null as unknown }));
vi.mock('../server/bookRequest', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../server/bookRequest')>()),
  lookupPublishedBook: async () => lookup.result,
}));

const BookPage = (await import('./BookPage.astro')).default;

let container: AstroContainer;
beforeAll(async () => {
  const renderers = await loadRenderers([getContainerRenderer()]);
  container = await AstroContainer.create({ renderers });
});

function render(result: BookLookup) {
  lookup.result = result;
  return container.renderToResponse(BookPage, {
    params: { slug: 'a-calm-book' },
    request: new Request('https://reader.example/b/a-calm-book/'),
  });
}

describe('/b/<slug>/ page', () => {
  it('renders a published book with its offline status', async () => {
    const response = await render({
      kind: 'ok',
      book: {
        bookId: 'b',
        publicationId: PUB_ID,
        slug: 'a-calm-book',
        publishedAt: '2026-12-17T10:00:00+00:00',
        manifest: fixture as unknown as CodexManifest,
        hasCover: false,
        assetBase: ASSET_BASE,
      },
      assetBaseUrl: PUBLIC_BASE,
      cover: null,
    } as BookLookup);
    expect(response.status).toBe(200);
    const html = await response.text();
    expect(html).toContain('id="codex-offline"');
    expect(html).toContain('Available offline');
  });

  it('renders the not-found page with a 404', async () => {
    const response = await render({ kind: 'not-found' });
    expect(response.status).toBe(404);
    expect(await response.text()).toContain('This book does not exist or is no longer published.');
  });
});
