import { experimental_AstroContainer as AstroContainer } from 'astro/container';
import { beforeAll, describe, expect, it } from 'vitest';
import Layout from './Layout.astro';

let container: AstroContainer;
beforeAll(async () => {
  container = await AstroContainer.create();
});

// Tests run with the static build's Vite config, where __CODEX_STATIC_PWA__ is true.
describe('Layout web app manifest link', () => {
  it('links the reader-wide manifest in the static build when the page has none', async () => {
    const html = await container.renderToString(Layout, { props: { title: 'A book' } });
    expect(html).toMatch(/<link rel="manifest" href="\/manifest\.webmanifest"/);
  });

  it("keeps a published book's own manifest", async () => {
    const html = await container.renderToString(Layout, {
      props: { title: 'A book', manifest: '/b/a-calm-book/manifest.webmanifest' },
    });
    expect(html).toContain('<link rel="manifest" href="/b/a-calm-book/manifest.webmanifest"');
    expect(html).not.toContain('href="/manifest.webmanifest"');
  });
});
