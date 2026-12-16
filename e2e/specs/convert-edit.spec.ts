/**
 * Main flow against the real editor and the LOCAL stack:
 * sign in -> upload a small synthetic PDF -> conversion (needs ./dev worker)
 * -> open the editor -> edit a block -> autosave -> reload (edit persisted)
 * -> restore a version (including keystrokes typed just before it) -> preview
 * -> delete the book (row, versions, PDF and images gone).
 *
 * Locators use roles and labels from the editor's screens, not CSS.
 * Not run locally by the integration agent: run it with the CI e2e job
 * (workflow_dispatch) or `./dev e2e`.
 */
import type { Page } from '@playwright/test';
import { SAMPLE_PDF, expect, signIn, test } from '../support/fixtures';
import { signInApi, userHeaders, type StackEnv, type TestUser } from '../support/local-stack';

const BOOK_TITLE = 'a_simple_prose'; // titleFromFileName() of the sample PDF

/** The first editable paragraph of the book. */
const firstParagraph = (page: Page) => page.getByRole('textbox', { name: 'Paragraph text' }).first();

async function typeAtEnd(page: Page, text: string) {
  const p = firstParagraph(page);
  await p.click();
  await page.keyboard.press('ControlOrMeta+End');
  await page.keyboard.type(text);
}

async function restoreVersion(page: Page, version: number) {
  await page.getByRole('button', { name: /^Version \d+/ }).click();
  await page.getByRole('button', { name: `Restore version ${version}` }).click();
  const dialog = page.getByRole('dialog', { name: `Restore version ${version}?` });
  await dialog.getByRole('button', { name: 'Restore' }).click();
}

/** Every manifest version of the book, as its owner sees them through the API. */
async function versionsApi(stack: StackEnv, user: TestUser, bookId: string) {
  const token = await signInApi(stack, user);
  const res = await fetch(
    `${stack.url}/rest/v1/manifest_versions?book_id=eq.${bookId}&select=version,source,manifest&order=version.asc`,
    { headers: userHeaders(stack, token) },
  );
  expect(res.ok).toBe(true);
  return (await res.json()) as { version: number; source: string; manifest: unknown }[];
}

/** Object names under a storage prefix, listed as the owner. */
async function listObjects(stack: StackEnv, user: TestUser, bucket: string, prefix: string): Promise<string[]> {
  const token = await signInApi(stack, user);
  const res = await fetch(`${stack.url}/storage/v1/object/list/${bucket}`, {
    method: 'POST',
    headers: { ...userHeaders(stack, token), 'Content-Type': 'application/json' },
    body: JSON.stringify({ prefix, limit: 1000, offset: 0 }),
  });
  expect(res.ok).toBe(true);
  return ((await res.json()) as { name: string }[]).map((o) => o.name);
}

test.describe('convert and edit', () => {
  test('upload, convert, edit, autosave, reload, restore, preview and delete', async ({ page, stack, userA }) => {
    await signIn(page, userA);

    // Upload
    await page.getByRole('button', { name: 'Upload PDF' }).click();
    await page.getByLabel('Choose a PDF file').setInputFiles(SAMPLE_PDF);
    const card = page.getByRole('listitem').filter({ has: page.getByRole('heading', { name: BOOK_TITLE }) });
    await expect(card).toBeVisible();

    // Conversion: ./dev worker turns 'processing' into 'completed' (live via Realtime).
    await expect(card.getByText('Ready', { exact: true })).toBeVisible({ timeout: 90_000 });

    // Editor
    await card.getByRole('link', { name: 'Open' }).click();
    await expect(page).toHaveURL(/\/books\/[0-9a-f-]{36}$/);
    const bookId = /\/books\/([0-9a-f-]{36})$/.exec(page.url())![1];
    await expect(page.getByRole('button', { name: 'Version 1' })).toBeVisible();
    await expect(firstParagraph(page)).toBeVisible();

    // Edit a block; autosave (1.5 s debounce) stores it.
    const marker = `e2e-edit-${Date.now()}`;
    await typeAtEnd(page, ` ${marker}`);
    const saveState = page.getByTestId('save-state');
    await expect(saveState).toHaveText(/^Saved at/, { timeout: 15_000 });
    await expect(page.getByRole('button', { name: 'Version 2' })).toBeVisible();

    // Reload: the edit is persisted.
    await page.reload();
    await expect(firstParagraph(page)).toContainText(marker);

    // Restore version 1 (the parse): the edit is gone from the page, but kept in the history.
    await restoreVersion(page, 1);
    await expect(page.getByText('Version 1 was restored as version 3.')).toBeVisible();
    await expect(firstParagraph(page)).not.toContainText(marker);

    // Keystrokes typed right before a restore are saved first, not dropped.
    const late = `e2e-late-${Date.now()}`;
    await typeAtEnd(page, ` ${late}`);
    await expect(saveState).toHaveText('Unsaved changes');
    await restoreVersion(page, 2);
    await expect(page.getByText(/^Version 2 was restored as version \d+\.$/)).toBeVisible();
    await expect(firstParagraph(page)).toContainText(marker);
    const versions = await versionsApi(stack, userA, bookId);
    expect(versions.some((v) => v.source === 'edit' && JSON.stringify(v.manifest).includes(late))).toBe(true);

    // Preview renders the current text with the reader components.
    await page.getByRole('button', { name: 'Preview' }).click();
    await expect(page.getByRole('article', { name: 'Book content' }).getByText(marker, { exact: false })).toBeVisible();
    await page.getByRole('button', { name: 'Back to editing' }).click();

    // Delete from the library: the row, its versions, its PDF and its images go.
    await page.getByRole('link', { name: 'Back to your books' }).click();
    await expect(page.getByRole('heading', { name: 'Your books' })).toBeVisible();
    await card.getByRole('button', { name: 'Delete' }).click();
    await page.getByRole('dialog', { name: `Delete “${BOOK_TITLE}”?` }).getByRole('button', { name: 'Delete book' }).click();
    await expect(page.getByText(`“${BOOK_TITLE}” was deleted.`)).toBeVisible();
    await expect(card).toHaveCount(0);

    expect(await versionsApi(stack, userA, bookId)).toEqual([]);
    for (const v of versions) {
      expect(await listObjects(stack, userA, 'book_images', `${userA.id}/${bookId}/p${v.version}`)).toEqual([]);
    }
    expect(await listObjects(stack, userA, 'book_images', `${userA.id}/${bookId}`)).toEqual([]);
    const pdfs = await listObjects(stack, userA, 'raw_pdfs', userA.id);
    expect(pdfs.filter((name) => name.startsWith('a-simple-prose_'))).toEqual([]);
  });
});
