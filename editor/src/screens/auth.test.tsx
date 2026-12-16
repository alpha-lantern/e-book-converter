import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MOCK_DEMO_USER } from '../data/mockUser';
import { renderApp, testBackend } from '../test/render';

describe('sign-in', () => {
  it('redirects signed-out users to sign-in and signs in', async () => {
    const user = userEvent.setup();
    renderApp('/', testBackend());
    expect(await screen.findByRole('heading', { name: 'Sign in to Codex' })).toBeInTheDocument();
    await user.type(screen.getByLabelText('Email'), MOCK_DEMO_USER.email);
    await user.type(screen.getByLabelText(/^password$/i), MOCK_DEMO_USER.password);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByRole('heading', { name: 'Your books' })).toBeInTheDocument();
  });

  it('shows an error for a wrong password', async () => {
    const user = userEvent.setup();
    renderApp('/sign-in', testBackend());
    await user.type(await screen.findByLabelText('Email'), MOCK_DEMO_USER.email);
    await user.type(screen.getByLabelText(/^password$/i), 'not-the-password');
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/do not match an account/);
  });

  it('can reveal the password and links to sign-up and reset', async () => {
    const user = userEvent.setup();
    renderApp('/sign-in', testBackend());
    const pw = await screen.findByLabelText(/^password$/i);
    expect(pw).toHaveAttribute('type', 'password');
    await user.click(screen.getByRole('button', { name: 'Show password' }));
    expect(pw).toHaveAttribute('type', 'text');
    expect(screen.getByRole('link', { name: 'Create an account' })).toHaveAttribute('href', '/sign-up');
    expect(screen.getByRole('link', { name: 'Forgot password?' })).toHaveAttribute('href', '/forgot-password');
    expect(screen.queryByText(/invite-only/i)).not.toBeInTheDocument();
  });
});

describe('sign-up', () => {
  it('rejects a weak password before calling the backend', async () => {
    const user = userEvent.setup();
    const backend = testBackend();
    const spy = vi.spyOn(backend.auth, 'signUp');
    renderApp('/sign-up', backend);
    await user.type(await screen.findByLabelText('Email'), 'new.writer@example.com');
    await user.type(screen.getByLabelText(/^password$/i), 'password');
    expect(screen.getByText('Strength: Too weak')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Create account' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/stronger password.*at least 10/);
    expect(spy).not.toHaveBeenCalled();
  });

  it('asks the new user to confirm their email, then lets them sign in', async () => {
    const user = userEvent.setup();
    const backend = testBackend();
    renderApp('/sign-up', backend);
    await user.type(await screen.findByLabelText('Email'), 'new.writer@example.com');
    await user.type(screen.getByLabelText(/^password$/i), 'lantern orchard ferry 9');
    await user.type(screen.getByLabelText(/^confirm password$/i), 'lantern orchard ferry 9');
    await user.click(screen.getByRole('button', { name: 'Create account' }));
    expect(await screen.findByRole('heading', { name: 'Check your email' })).toBeInTheDocument();
    expect(screen.getByText('new.writer@example.com')).toBeInTheDocument();

    // Not confirmed yet: sign-in explains why.
    await user.click(screen.getByRole('link', { name: 'Go to sign in' }));
    await user.type(await screen.findByLabelText('Email'), 'new.writer@example.com');
    await user.type(screen.getByLabelText(/^password$/i), 'lantern orchard ferry 9');
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/Confirm your email/);

    backend.debug.confirmEmail('new.writer@example.com');
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByRole('heading', { name: 'Your books' })).toBeInTheDocument();
    expect(await screen.findByText('No books yet.')).toBeInTheDocument();
  });

  it('checks that the passwords match', async () => {
    const user = userEvent.setup();
    renderApp('/sign-up', testBackend());
    await user.type(await screen.findByLabelText('Email'), 'a.b@example.com');
    await user.type(screen.getByLabelText(/^password$/i), 'lantern orchard ferry 9');
    await user.type(screen.getByLabelText(/^confirm password$/i), 'lantern orchard ferry 8');
    await user.click(screen.getByRole('button', { name: 'Create account' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/do not match/);
  });
});

describe('password reset', () => {
  it('confirms without revealing whether the account exists', async () => {
    const user = userEvent.setup();
    renderApp('/forgot-password', testBackend());
    await user.type(await screen.findByLabelText('Email'), 'someone@example.com');
    await user.click(screen.getByRole('button', { name: 'Send reset link' }));
    expect(await screen.findByText(/If an account exists for/)).toBeInTheDocument();
  });

  it('shows an expired-link message without a session', async () => {
    renderApp('/set-password', testBackend());
    expect(await screen.findByRole('heading', { name: 'This link has expired' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Send a new link' })).toHaveAttribute('href', '/forgot-password');
  });

  it('sets a new password from a reset link', async () => {
    const user = userEvent.setup();
    const backend = testBackend();
    backend.debug.openResetLink(MOCK_DEMO_USER.email);
    const spy = vi.spyOn(backend.auth, 'setPassword');
    renderApp('/set-password', backend);
    await user.type(await screen.findByLabelText(/^new password$/i), 'short');
    await user.click(screen.getByRole('button', { name: 'Save password' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/at least 10/);
    await user.clear(screen.getByLabelText(/^new password$/i));
    await user.type(screen.getByLabelText(/^new password$/i), 'quiet harbour lamps 42');
    await user.type(screen.getByLabelText(/^confirm new password$/i), 'quiet harbour lamps 42');
    await user.click(screen.getByRole('button', { name: 'Save password' }));
    await waitFor(() => expect(spy).toHaveBeenCalledWith('quiet harbour lamps 42'));
    expect(await screen.findByText('Your new password is saved.')).toBeInTheDocument();
  });
});
