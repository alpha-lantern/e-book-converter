/**
 * Phase 3 publishing, end to end against the LOCAL stack, the publish-book
 * function (served by the local edge runtime) and the hosted reader
 * (`astro preview` of the hosted build, see playwright.config.ts):
 *
 *   upload -> conversion with a parsed cover -> publish (rights required)
 *   -> public page in a fresh context (text, public images, head tags, noindex)
 *   -> anonymous access to private data is refused
 *   -> edits stay private until "Update published book"
 *   -> hidden blocks are left out of the public HTML
 *   -> custom cover -> republish -> og:image moves to the new publication
 *   -> slug locked while published -> offline reading (Chromium)
 *   -> unpublish (404, public files gone) -> slug change allowed
 *   -> deleting a published book removes its public files.
 *
 * The steps share one book and one user (worker-scoped fixture), so they run
 * as a serial group: after a failure the later steps do not run, and a retry
 * repeats the whole flow from the upload. Not run locally by the integration agent: CI's e2e job (workflow_dispatch)
 * or `./dev e2e`.
 */
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import type { Browser, Page } from '@playwright/test';
import { SAMPLE_PDF, expect, signIn, test } from '../support/fixtures';
import { signInApi, userHeaders, type StackEnv } from '../support/local-stack';
import {
  bookAdmin,
  currentImagesAdmin,
  listFilesAdmin,
  makePng,
  readerUrl,
} from '../support/publishing';

/** Synthetic gold PDF with one embedded raster image and a caption (engine/gold/generate.py). */
const IMAGE_PDF = resolve(SAMPLE_PDF, '../h_image_caption.pdf');
const FIRST_TEXT = 'Bedtime stories grew longer';
const HIDE_TEXT = 'Borrowed tools have a way of disappearing';

const RUN = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
const TITLE = `publish-e2e-${RUN}`;
const PUBLIC_IMAGE_PREFIX = '/storage/v1/object/public/published/';

let bookId = '';

test.describe.configure({ mode: 'serial' });

async function openBook(page: Page) {
  await page.goto(`/books/${bookId}`);
  await expect(page.getByRole('heading', { name: 'Publishing' })).toBeVisible();
}

async function publishFromPanel(page: Page, update: boolean) {
  await page.getByLabel('I have the rights to publish this book').check();
  await page.getByRole('button', { name: update ? 'Update published book' : 'Publish', exact: true }).click();
  await expect(
    page.getByText(update ? 'The published book was updated.' : 'The book is published. Anyone with the link can read it.'),
  ).toBeVisible({ timeout: 30_000 });
}

async function waitSaved(page: Page) {
  await expect(page.getByTestId('save-state')).toHaveText(/^Saved at/, { timeout: 15_000 });
}

async function slugOf(stack: StackEnv): Promise<string> {
  const row = await bookAdmin(stack, bookId);
  if (!row) throw new Error('book row missing');
  return row.slug;
}

/** The public page's HTML, fetched without any session. */
async function publicHtml(stack: StackEnv): Promise<{ status: number; html: string; headers: Headers }> {
  const res = await fetch(`${readerUrl()}/b/${await slugOf(stack)}/`, { redirect: 'manual' });
  return { status: res.status, html: await res.text(), headers: res.headers };
}

/** A fresh browser context: no editor session, no cookies. */
async function anonymousPage(browser: Browser) {
  const context = await browser.newContext();
  return { context, page: await context.newPage() };
}

async function ogImage(page: Page): Promise<string> {
  return (await page.locator('meta[property="og:image"]').getAttribute('content')) ?? '';
}

test.describe('publishing', () => {
  test('upload and convert: the library shows the parsed cover', async ({ page, stack, userA }) => {
    await signIn(page, userA);
    await page.getByRole('button', { name: 'Upload PDF' }).click();
    await page.getByLabel('Choose a PDF file').setInputFiles({
      name: `${TITLE}.pdf`,
      mimeType: 'application/pdf',
      buffer: await readFile(IMAGE_PDF),
    });
    const card = page.getByRole('listitem').filter({ has: page.getByRole('heading', { name: TITLE }) });
    await expect(card).toBeVisible();
    await expect(card.getByText('Ready', { exact: true })).toBeVisible({ timeout: 90_000 });

    await card.getByRole('link', { name: 'Open' }).click();
    await expect(page).toHaveURL(/\/books\/[0-9a-f-]{36}$/);
    bookId = /\/books\/([0-9a-f-]{36})$/.exec(page.url())![1];

    const row = await bookAdmin(stack, bookId);
    expect(row?.parsed_cover_prefix).toMatch(/^p\d+$/);

    // Back in the library the card shows the cover image (a signed URL that loads).
    await page.getByRole('link', { name: 'Back to your books' }).click();
    const cover = card.getByTestId('book-cover');
    await expect(cover).toBeVisible();
    await expect.poll(() => cover.evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth > 0)).toBe(true);
  });

  test('publishing needs the rights confirmation', async ({ page, stack, userA }) => {
    expect(bookId).not.toBe('');
    // The function itself refuses a publish without confirm_rights.
    const token = await signInApi(stack, userA);
    const res = await fetch(`${stack.url}/functions/v1/publish-book`, {
      method: 'POST',
      headers: { ...userHeaders(stack, token), 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'publish', book_id: bookId }),
    });
    expect(res.status).toBe(400);
    expect(((await res.json()) as { error?: string }).error).toBe('not_allowed');

    await signIn(page, userA);
    await openBook(page);
    await expect(page.getByText('Not published.')).toBeVisible();
    await page.getByRole('button', { name: 'Publish', exact: true }).click();
    await expect(page.getByText('Confirm that you have the rights to publish this book.')).toBeVisible();
    expect((await bookAdmin(stack, bookId))?.is_published).toBe(false);

    await publishFromPanel(page, false);
    await expect(page.getByText(/^Published on /)).toBeVisible();
    const row = await bookAdmin(stack, bookId);
    expect(row?.is_published).toBe(true);
    expect(row?.current_publication).toMatch(/^[0-9a-f-]{36}$/);
    // Copy link points at the hosted reader.
    await expect(page.getByRole('link', { name: `${readerUrl()}/b/${row!.slug}` })).toBeVisible();
  });

  test('the public page renders without a session', async ({ browser, stack }) => {
    const row = (await bookAdmin(stack, bookId))!;
    const { context, page } = await anonymousPage(browser);
    try {
      const response = await page.goto(`${readerUrl()}/b/${row.slug}/`);
      expect(response?.status()).toBe(200);
      const headers = response!.headers();
      expect(headers['x-robots-tag']).toContain('noindex');
      expect(headers['cache-control']).toBe('public, max-age=0, s-maxage=60');
      expect(headers['content-security-policy']).toContain("frame-ancestors 'none'");
      expect(headers['x-codex-publication']).toBe(row.current_publication);

      await expect(page.getByText(FIRST_TEXT)).toBeVisible();
      await expect(page).toHaveTitle(TITLE);
      await expect(page.locator('meta[name="robots"]')).toHaveAttribute('content', /noindex/);
      await expect(page.locator('link[rel="canonical"]')).toHaveAttribute('href', `${readerUrl()}/b/${row.slug}/`);
      await expect(page.locator('meta[property="og:title"]')).toHaveAttribute('content', TITLE);
      const og = await ogImage(page);
      expect(og).toBe(`${stack.url}${PUBLIC_IMAGE_PREFIX}${bookId}/${row.current_publication}/cover.webp`);

      // Every image comes from the publication's public folder, and loads.
      const srcs = await page.locator('img').evaluateAll((imgs) => imgs.map((i) => (i as HTMLImageElement).src));
      const bookImages = srcs.filter((s) => s.includes('/storage/'));
      expect(bookImages.length).toBeGreaterThanOrEqual(2); // cover + the PDF's image
      for (const src of bookImages) {
        expect(src.startsWith(`${stack.url}${PUBLIC_IMAGE_PREFIX}${bookId}/${row.current_publication}/`)).toBe(true);
        const img = await fetch(src);
        expect(img.status).toBe(200);
        expect(img.headers.get('content-type')).toMatch(/^image\//);
        // publish-book copies with a one-day Cache-Control: it bounds how long a takedown takes.
        expect(img.headers.get('cache-control')).toContain('max-age=86400');
      }
      const cover = page.getByRole('img', { name: `Cover of ${TITLE}` });
      await expect.poll(() => cover.evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth > 0)).toBe(true);
      const figure = page.locator('figure img').first();
      await figure.scrollIntoViewIfNeeded();
      await expect.poll(() => figure.evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth > 0)).toBe(true);

      // The per-book web app manifest (cached by the offline worker).
      const wm = await fetch(`${readerUrl()}/b/${row.slug}/manifest.webmanifest`);
      expect(wm.status, 'manifest.webmanifest').toBe(200);
      expect(((await wm.json()) as { scope?: string }).scope).toBe(`/b/${row.slug}/`);
      const sw = await fetch(`${readerUrl()}/b/${row.slug}/sw.js`);
      expect(sw.status, 'sw.js').toBe(200);
      expect(sw.headers.get('content-type')).toContain('javascript');

      // No-slash form redirects to the scope URL.
      const bare = await fetch(`${readerUrl()}/b/${row.slug}`, { redirect: 'manual' });
      expect(bare.status).toBe(301);
      // Unknown slugs are a 404 that is not stored by browsers.
      const missing = await fetch(`${readerUrl()}/b/no-such-book-${RUN}/`);
      expect(missing.status).toBe(404);
    } finally {
      await context.close();
    }
  });

  test('anonymous visitors cannot read private data', async ({ stack }) => {
    const row = (await bookAdmin(stack, bookId))!;
    const anon = { apikey: stack.anonKey, Authorization: `Bearer ${stack.anonKey}` };
    const { assetPrefix, srcs } = await currentImagesAdmin(stack, bookId, row.current_version!);
    const asset = srcs.find((s) => s.startsWith('assets/'));
    expect(asset).toBeTruthy();
    const privatePath = `${row.owner_id}/${bookId}/${assetPrefix}/${asset!.slice('assets/'.length)}`;

    // The private images: not public, and a signed path without a token is refused.
    for (const url of [
      `${stack.url}/storage/v1/object/public/book_images/${privatePath}`,
      `${stack.url}/storage/v1/object/sign/book_images/${privatePath}`,
      `${stack.url}/storage/v1/object/authenticated/book_images/${privatePath}`,
    ]) {
      const res = await fetch(url, { headers: url.includes('/authenticated/') ? anon : {} });
      expect(res.ok, url.replace(stack.url, '')).toBe(false);
    }
    const parsedCover = `${row.owner_id}/${bookId}/${row.parsed_cover_prefix}/cover.webp`;
    expect((await fetch(`${stack.url}/storage/v1/object/public/book_images/${parsedCover}`)).ok).toBe(false);

    // Live data and publication rows are not readable through REST.
    for (const table of ['codex_manifests', 'publications', 'manifest_versions', 'books']) {
      const column = table === 'books' ? 'id' : 'book_id';
      const res = await fetch(`${stack.url}/rest/v1/${table}?${column}=eq.${bookId}&select=*`, { headers: anon });
      if (res.ok) expect(await res.json(), table).toEqual([]);
      else expect([401, 403, 404], table).toContain(res.status);
    }

    // The public bucket can be read by path, but not listed or written.
    const list = await fetch(`${stack.url}/storage/v1/object/list/published`, {
      method: 'POST',
      headers: { ...anon, 'Content-Type': 'application/json' },
      body: JSON.stringify({ prefix: bookId, limit: 100, offset: 0 }),
    });
    if (list.ok) expect(await list.json()).toEqual([]);
    const write = await fetch(`${stack.url}/storage/v1/object/published/${bookId}/${crypto.randomUUID()}/cover.webp`, {
      method: 'POST',
      headers: { ...anon, 'Content-Type': 'image/webp' },
      body: Buffer.from('RIFF'),
    });
    expect(write.ok).toBe(false);

    // get_published_book answers null for an unpublished or unknown slug.
    const rpc = await fetch(`${stack.url}/rest/v1/rpc/get_published_book?p_slug=no-such-book-${RUN}`, { headers: anon });
    expect(rpc.ok).toBe(true);
    expect((await rpc.text()).trim()).toMatch(/^(null)?$/);
  });

  test('edits stay private until the published book is updated', async ({ page, stack, userA }) => {
    await signIn(page, userA);
    await openBook(page);
    const marker = `e2e-public-${RUN}`;
    const first = page.getByRole('textbox', { name: 'Paragraph text' }).filter({ hasText: FIRST_TEXT });
    await first.click();
    await page.keyboard.press('ControlOrMeta+End');
    await page.keyboard.type(` ${marker}`);
    await waitSaved(page);

    await page.reload();
    await expect(page.getByText('Changes not yet published.')).toBeVisible();
    let pub = await publicHtml(stack);
    expect(pub.status).toBe(200);
    expect(pub.html).toContain(FIRST_TEXT);
    expect(pub.html).not.toContain(marker);

    await publishFromPanel(page, true);
    await expect(page.getByText('Changes not yet published.')).toHaveCount(0);
    pub = await publicHtml(stack);
    expect(pub.html).toContain(marker);
  });

  test('hidden blocks are left out of the public page', async ({ page, stack, userA }) => {
    expect((await publicHtml(stack)).html).toContain(HIDE_TEXT);
    await signIn(page, userA);
    await openBook(page);
    await page.getByRole('textbox', { name: 'Paragraph text' }).filter({ hasText: HIDE_TEXT }).click();
    await page.getByRole('button', { name: 'Hide from readers' }).click();
    await expect(page.getByRole('button', { name: 'Hide from readers' })).toHaveAttribute('aria-pressed', 'true');
    await waitSaved(page);

    await publishFromPanel(page, true);
    const pub = await publicHtml(stack);
    expect(pub.html).toContain(FIRST_TEXT);
    expect(pub.html).not.toContain(HIDE_TEXT);
  });

  test('a custom cover shows in the library and, after republishing, in og:image', async ({ page, browser, stack, userA }) => {
    const before = (await bookAdmin(stack, bookId))!;
    await signIn(page, userA);
    await openBook(page);
    await page.getByRole('tab', { name: 'Cover' }).click();
    await page.getByLabel('Cover image file').setInputFiles({
      name: 'cover.png',
      mimeType: 'image/png',
      buffer: makePng(120, 180, [200, 40, 40], [20, 60, 160]),
    });
    await expect(page.getByText('Cover updated.')).toBeVisible({ timeout: 30_000 });
    const afterUpload = (await bookAdmin(stack, bookId))!;
    expect(afterUpload.custom_cover_id).toMatch(/^[0-9a-f-]{36}$/);
    await expect(page.getByText('Changes not yet published.')).toBeVisible();

    // The library card uses the custom cover.
    await page.getByRole('link', { name: 'Back to your books' }).click();
    const card = page.getByRole('listitem').filter({ has: page.getByRole('heading', { name: TITLE }) });
    const cover = card.getByTestId('book-cover');
    await expect(cover).toHaveAttribute('src', new RegExp(`/covers/${afterUpload.custom_cover_id}\\.webp`));
    await expect.poll(() => cover.evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth > 0)).toBe(true);

    await card.getByRole('link', { name: 'Open' }).click();
    await publishFromPanel(page, true);
    const after = (await bookAdmin(stack, bookId))!;
    expect(after.current_publication).not.toBe(before.current_publication);

    const { context, page: reader } = await anonymousPage(browser);
    try {
      await reader.goto(`${readerUrl()}/b/${after.slug}/`);
      const og = await ogImage(reader);
      expect(og).toBe(`${stack.url}${PUBLIC_IMAGE_PREFIX}${bookId}/${after.current_publication}/cover.webp`);
      expect((await fetch(og)).status).toBe(200);
    } finally {
      await context.close();
    }
    // The previous publication's files were deleted.
    expect(await listFilesAdmin(stack, 'published', `${bookId}/${before.current_publication}`)).toEqual([]);
  });

  test('the web address cannot change while the book is published', async ({ page, stack, userA }) => {
    const row = (await bookAdmin(stack, bookId))!;
    const token = await signInApi(stack, userA);
    const res = await fetch(`${stack.url}/rest/v1/books?id=eq.${bookId}`, {
      method: 'PATCH',
      headers: { ...userHeaders(stack, token), 'Content-Type': 'application/json', Prefer: 'return=minimal' },
      body: JSON.stringify({ slug: `moved-${RUN}` }),
    });
    expect(res.ok).toBe(false);
    expect(((await res.json()) as { message?: string }).message).toBe('not_allowed');
    expect((await bookAdmin(stack, bookId))?.slug).toBe(row.slug);

    await signIn(page, userA);
    await openBook(page);
    await expect(page.getByLabel('Web address')).toHaveAttribute('readonly', '');
    await expect(page.getByRole('button', { name: 'Update address' })).toHaveCount(0);
  });

  test('a visited book can be read offline', async ({ browser, browserName, stack }) => {
    test.skip(browserName !== 'chromium', 'offline emulation with service workers is checked in Chromium');
    const row = (await bookAdmin(stack, bookId))!;
    const { context, page } = await anonymousPage(browser);
    try {
      await page.goto(`${readerUrl()}/b/${row.slug}/`);
      await expect(page.getByText(FIRST_TEXT)).toBeVisible();
      await page.evaluate(async () => {
        await navigator.serviceWorker.ready;
      });
      try {
        await expect(page.getByText('Available offline')).toBeVisible({ timeout: 90_000 });
      } catch (err) {
        // What the worker managed to cache, for the CI log.
        const state = await page.evaluate(async () => {
          const out: Record<string, string[]> = {};
          for (const name of await caches.keys()) {
            out[name] = (await (await caches.open(name)).keys()).map((r) => r.url);
          }
          const visible = Array.from(document.querySelectorAll<HTMLElement>('#codex-offline [data-state]'))
            .filter((el) => !el.hidden)
            .map((el) => el.dataset.state ?? '');
          return { caches: out, indicator: visible };
        });
        console.log('offline diagnostics:', JSON.stringify(state, null, 1));
        // Fetch and store the web manifest the way the worker does, inside the worker.
        for (const worker of context.serviceWorkers()) {
          const probe = await worker
            .evaluate(async (url) => {
              try {
                const res = await fetch(url, { mode: 'same-origin', credentials: 'omit' });
                const headers: string[] = [];
                res.headers.forEach((v, k) => headers.push(`${k}: ${v}`));
                let put = 'ok';
                try {
                  await (await caches.open('codex-probe')).put(url, res.clone());
                } catch (e) {
                  put = String(e);
                }
                return { status: res.status, type: res.type, redirected: res.redirected, url: res.url, headers, put };
              } catch (e) {
                return { error: String(e) };
              }
            }, `${readerUrl()}/b/${row.slug}/manifest.webmanifest`)
            .catch((e) => ({ evaluateError: String(e) }));
          console.log('worker manifest probe:', worker.url(), JSON.stringify(probe, null, 1));
        }
        throw err;
      }

      await context.setOffline(true);
      await page.reload();
      await expect(page.getByText(FIRST_TEXT)).toBeVisible();
      const cover = page.getByRole('img', { name: `Cover of ${TITLE}` });
      await expect.poll(() => cover.evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth > 0)).toBe(true);
    } finally {
      await context.setOffline(false).catch(() => {});
      await context.close();
    }
  });

  test('unpublishing removes the page and the public files; then the address can change', async ({ page, stack, userA }) => {
    const row = (await bookAdmin(stack, bookId))!;
    const before = await publicHtml(stack);
    const imageUrls = [...before.html.matchAll(/https?:\/\/[^"'\s]+\/storage\/v1\/object\/public\/published\/[^"'\s]+/g)]
      .map((m) => m[0].replaceAll('&amp;', '&'));
    expect(imageUrls.length).toBeGreaterThan(0);

    await signIn(page, userA);
    await openBook(page);
    await page.getByRole('button', { name: 'Unpublish' }).click();
    await page.getByRole('dialog', { name: `Unpublish “${TITLE}”?` }).getByRole('button', { name: 'Unpublish' }).click();
    await expect(page.getByText('The book is no longer published. Its link stops working.')).toBeVisible({ timeout: 30_000 });

    expect((await publicHtml(stack)).status).toBe(404);
    for (const url of new Set(imageUrls)) {
      expect([400, 404]).toContain((await fetch(url)).status);
    }
    expect(await listFilesAdmin(stack, 'published', `${bookId}/${row.current_publication}`)).toEqual([]);

    // Unpublished: the address is editable again.
    const newSlug = `moved-${RUN}`;
    const field = page.getByLabel('Web address');
    await expect(field).not.toHaveAttribute('readonly', '');
    await field.fill(newSlug);
    await page.getByRole('button', { name: 'Update address' }).click();
    await expect(page.getByText('Web address updated.')).toBeVisible();
    expect((await bookAdmin(stack, bookId))?.slug).toBe(newSlug);
  });

  test('deleting a published book removes its public files', async ({ page, stack, userA }) => {
    await signIn(page, userA);
    await openBook(page);
    await publishFromPanel(page, false);
    const row = (await bookAdmin(stack, bookId))!;
    expect(row.is_published).toBe(true);
    expect((await listFilesAdmin(stack, 'published', bookId)).length).toBeGreaterThan(0);

    await page.getByRole('link', { name: 'Back to your books' }).click();
    const card = page.getByRole('listitem').filter({ has: page.getByRole('heading', { name: TITLE }) });
    await card.getByRole('button', { name: 'Delete' }).click();
    await page.getByRole('dialog', { name: `Delete “${TITLE}”?` }).getByRole('button', { name: 'Delete book' }).click();
    await expect(page.getByText(`“${TITLE}” was deleted.`)).toBeVisible({ timeout: 30_000 });

    expect(await bookAdmin(stack, bookId)).toBeNull();
    expect(await listFilesAdmin(stack, 'published', bookId)).toEqual([]);
    expect(await listFilesAdmin(stack, 'book_images', `${row.owner_id}/${bookId}`)).toEqual([]);
    expect((await fetch(`${readerUrl()}/b/${row.slug}/`)).status).toBe(404);
  });
});
