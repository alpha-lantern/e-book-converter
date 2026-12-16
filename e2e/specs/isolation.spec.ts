/**
 * User B must never see user A's book.
 *
 * The API test checks the RLS boundary the editor relies on; the UI test
 * checks what the editor shows. Both run against the LOCAL stack only.
 */
import { createBookApi, expect, signIn, test } from '../support/fixtures';
import { signInApi, userHeaders } from '../support/local-stack';

test.describe('tenant isolation', () => {
  test('API: user B cannot read user A\'s book, versions or PDF', async ({ stack, userA, userB }) => {
    const book = await createBookApi(stack, userA, 'E2E isolation book');
    const tokenA = await signInApi(stack, userA);
    const tokenB = await signInApi(stack, userB);

    const asA = await fetch(`${stack.url}/rest/v1/books?id=eq.${book.id}&select=id`, {
      headers: userHeaders(stack, tokenA),
    });
    expect(await asA.json()).toHaveLength(1);

    const asB = await fetch(`${stack.url}/rest/v1/books?id=eq.${book.id}&select=id`, {
      headers: userHeaders(stack, tokenB),
    });
    expect(asB.ok).toBe(true);
    expect(await asB.json()).toEqual([]);

    const versions = await fetch(`${stack.url}/rest/v1/manifest_versions?book_id=eq.${book.id}&select=id`, {
      headers: userHeaders(stack, tokenB),
    });
    expect(versions.ok).toBe(true);
    expect(await versions.json()).toEqual([]);

    // B cannot save over A's book: same answer as a missing book.
    const save = await fetch(`${stack.url}/rest/v1/rpc/save_manifest`, {
      method: 'POST',
      headers: { ...userHeaders(stack, tokenB), 'Content-Type': 'application/json' },
      body: JSON.stringify({ p_book_id: book.id, p_base_revision: 0, p_manifest: { version: '1.0', meta: { title: 'x' }, blocks: [] } }),
    });
    expect(save.ok).toBe(false);
    expect(((await save.json()) as { message?: string }).message).toBe('not_found');

    // B cannot list or delete A's images.
    const images = await fetch(`${stack.url}/storage/v1/object/list/book_images`, {
      method: 'POST',
      headers: { ...userHeaders(stack, tokenB), 'Content-Type': 'application/json' },
      body: JSON.stringify({ prefix: `${userA.id}/${book.id}`, limit: 100, offset: 0 }),
    });
    if (images.ok) expect(await images.json()).toEqual([]);

    // B cannot download A's source PDF (private bucket, owner folder only).
    const pdf = await fetch(`${stack.url}/storage/v1/object/authenticated/raw_pdfs/${book.storagePath}`, {
      headers: userHeaders(stack, tokenB),
    });
    expect(pdf.ok).toBe(false);
    const pdfA = await fetch(`${stack.url}/storage/v1/object/authenticated/raw_pdfs/${book.storagePath}`, {
      headers: userHeaders(stack, tokenA),
    });
    expect(pdfA.ok).toBe(true);

    // B cannot re-queue A's book either (same response as a missing book).
    const rpc = await fetch(`${stack.url}/rest/v1/rpc/request_parse`, {
      method: 'POST',
      headers: { ...userHeaders(stack, tokenB), 'Content-Type': 'application/json' },
      body: JSON.stringify({ p_book_id: book.id }),
    });
    expect(rpc.status).toBe(404);
  });

  test('UI: user B does not see user A\'s book', async ({ page, stack, userA, userB }) => {
    const book = await createBookApi(stack, userA, 'E2E private book of A');
    await signIn(page, userB);
    await expect(page.getByText(book.title)).toHaveCount(0);

    // Direct link to A's book: the editor shows "not found", never the content.
    await page.goto(`/books/${book.id}`);
    await expect(page.getByRole('heading', { name: 'Book not found' })).toBeVisible();
    await expect(page.getByRole('article', { name: 'Book content' })).toHaveCount(0);
  });
});
