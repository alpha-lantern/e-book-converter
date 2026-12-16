/**
 * Open sign-up (CONTRACTS section 6): sign up through the UI, confirm the email
 * through the local stack's mail catcher (Mailpit/Inbucket), then sign in.
 *
 * fixme until the editor (agent C) exists. If the local stack has email
 * confirmations off ([auth.email] enable_confirmations = false), the
 * confirmation step is skipped and the user can sign in straight away.
 */
import { expect, test } from '../support/fixtures';
import { deleteUserByEmail, strongPassword, uniqueEmail, waitForConfirmationLink } from '../support/local-stack';

test.describe('sign-up', () => {
  test.fixme('sign up, confirm the email, sign in', async ({ page, stack }) => {
    const email = uniqueEmail('signup');
    const password = strongPassword();
    try {
      await page.goto('/');
      await page.getByRole('link', { name: /sign up|create account/i }).click();
      await page.getByLabel(/email/i).fill(email);
      await page.getByLabel(/^password$/i).fill(password);
      await page.getByRole('button', { name: /sign up|create account/i }).click();

      const checkEmail = page.getByText(/check your email|confirm your email/i);
      if (await checkEmail.isVisible({ timeout: 5_000 }).catch(() => false)) {
        const link = await waitForConfirmationLink(stack, email);
        await page.goto(link);
      }

      // Signed in (straight after confirming, or sign in explicitly).
      const library = page.getByRole('heading', { name: /books|library/i });
      if (!(await library.isVisible({ timeout: 5_000 }).catch(() => false))) {
        await page.goto('/');
        await page.getByLabel(/email/i).fill(email);
        await page.getByLabel(/^password$/i).fill(password);
        await page.getByRole('button', { name: /sign in|log in/i }).click();
      }
      await expect(library).toBeVisible();
    } finally {
      await deleteUserByEmail(stack, email);
    }
  });

  test.fixme('weak passwords are rejected', async ({ page }) => {
    await page.goto('/');
    await page.getByRole('link', { name: /sign up|create account/i }).click();
    await page.getByLabel(/email/i).fill(uniqueEmail('weak'));
    await page.getByLabel(/^password$/i).fill('password');
    await page.getByRole('button', { name: /sign up|create account/i }).click();
    await expect(page.getByText(/password/i).filter({ hasText: /weak|stronger|at least/i })).toBeVisible();
  });
});
