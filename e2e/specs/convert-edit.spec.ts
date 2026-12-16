/**
 * Main flow: sign in -> upload a small synthetic PDF -> wait for conversion
 * (needs ./dev worker running against the local stack) -> open the editor ->
 * edit a block -> save -> reload (edit persisted) -> preview.
 *
 * fixme until the editor (agent C) exists. Locators follow the screens in the
 * Phase 2 plan; adjust names here, not with CSS selectors, when the UI lands.
 */
import { SAMPLE_PDF, expect, signIn, test } from '../support/fixtures';

test.describe('convert and edit', () => {
  test.fixme('upload, convert, edit, save, reload and preview', async ({ page, userA }) => {
    await signIn(page, userA);

    // Upload
    await page.getByRole('button', { name: /upload|new book/i }).click();
    await page.getByLabel(/pdf/i).setInputFiles(SAMPLE_PDF);
    const card = page.getByRole('listitem').filter({ hasText: /simple prose|a_simple_prose/i });
    await expect(card).toBeVisible();

    // Conversion: ./dev worker turns 'processing' into 'completed' (live via Realtime).
    await expect(card.getByText(/ready|completed/i)).toBeVisible({ timeout: 90_000 });

    // Editor
    await card.getByRole('link', { name: /edit|open/i }).click();
    const firstParagraph = page.getByRole('textbox').first();
    await expect(firstParagraph).toBeVisible();
    const marker = ` e2e-edit-${Date.now()}`;
    await firstParagraph.click();
    await page.keyboard.press('End');
    await page.keyboard.type(marker);

    // Save (explicit save; autosave also lands within a few seconds)
    await page.getByRole('button', { name: /^save/i }).click();
    await expect(page.getByText(/saved/i)).toBeVisible();

    // Reload: the edit is persisted as a new version
    await page.reload();
    await expect(page.getByText(marker.trim())).toBeVisible();

    // Preview renders the edited text with the reader components
    await page.getByRole('button', { name: /preview/i }).click();
    await expect(page.getByRole('main').getByText(marker.trim())).toBeVisible();
  });
});
