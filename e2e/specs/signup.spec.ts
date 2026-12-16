/**
 * Open sign-up (CONTRACTS section 6): sign up through the UI, confirm the email
 * through the local stack's mail catcher (Mailpit/Inbucket), then sign in.
 *
 * supabase/config.toml has email confirmations off ([auth.email]
 * enable_confirmations = false), so sign-up usually signs the user in
 * straight away; with confirmations on, the spec opens the confirmation link
 * from the local mail catcher instead.
 */
import { expect, test } from '../support/fixtures';
import { deleteUserByEmail, strongPassword, uniqueEmail, waitForConfirmationLink } from '../support/local-stack';

test.describe('sign-up', () => {
  test('sign up, confirm the email if asked, sign in', async ({ page, stack }) => {
    const email = uniqueEmail('signup');
    const password = strongPassword();
    try {
      await page.goto('/sign-in');
      await page.getByRole('link', { name: 'Create an account' }).click();
      await expect(page.getByRole('heading', { name: 'Create your Codex account' })).toBeVisible();
      await page.getByLabel('Email').fill(email);
      await page.getByLabel('Password', { exact: true }).fill(password);
      await page.getByLabel('Confirm password', { exact: true }).fill(password);
      await page.getByRole('button', { name: 'Create account' }).click();

      const library = page.getByRole('heading', { name: 'Your books' });
      const checkEmail = page.getByRole('heading', { name: 'Check your email' });
      await expect(library.or(checkEmail)).toBeVisible();

      if (await checkEmail.isVisible()) {
        const link = await waitForConfirmationLink(stack, email);
        await page.goto(link);
        // The link lands on /sign-in?confirmed=1 (or signs in directly).
        if (!(await library.isVisible({ timeout: 5_000 }).catch(() => false))) {
          await page.goto('/sign-in');
          await page.getByLabel('Email').fill(email);
          await page.getByLabel('Password', { exact: true }).fill(password);
          await page.getByRole('button', { name: 'Sign in' }).click();
        }
      }
      await expect(library).toBeVisible();
      await expect(page.getByText('No books yet.')).toBeVisible();

      // Sign out and back in with the new account.
      await page.getByRole('button', { name: 'Sign out' }).click();
      await expect(page.getByRole('heading', { name: 'Sign in to Codex' })).toBeVisible();
      await page.getByLabel('Email').fill(email);
      await page.getByLabel('Password', { exact: true }).fill(password);
      await page.getByRole('button', { name: 'Sign in' }).click();
      await expect(library).toBeVisible();
    } finally {
      await deleteUserByEmail(stack, email);
    }
  });

  test('weak passwords are rejected before an account is created', async ({ page, stack }) => {
    const email = uniqueEmail('weak');
    try {
      await page.goto('/sign-up');
      await page.getByLabel('Email').fill(email);
      await page.getByLabel('Password', { exact: true }).fill('password');
      await page.getByLabel('Confirm password', { exact: true }).fill('password');
      await page.getByRole('button', { name: 'Create account' }).click();
      await expect(page.getByText(/^Choose a stronger password\./)).toBeVisible();
      await expect(page.getByRole('heading', { name: 'Create your Codex account' })).toBeVisible();
    } finally {
      await deleteUserByEmail(stack, email);
    }
  });
});
