import { useState, type FormEvent } from 'react';
import { Link } from 'react-router';
import { useBackend } from '../app/BackendContext';
import { Alert } from '../components/Alert';
import { TextField } from '../components/Field';
import { btn } from '../shared/ui';
import { AuthLayout, authErrorText } from './AuthLayout';

export function ForgotPassword() {
  const { backend } = useBackend();
  const [email, setEmail] = useState('');
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!email.trim()) return setError('Enter your email address.');
    setBusy(true);
    setError(null);
    try {
      await backend.auth.sendPasswordReset(email);
      setSent(true);
    } catch (err) {
      setError(authErrorText(err, 'The reset email could not be sent. Try again.'));
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthLayout
      title="Reset your password"
      intro="We'll email you a link to choose a new password."
      footer={
        <Link to="/sign-in" className="font-semibold text-indigo-700 underline underline-offset-2">
          Back to sign in
        </Link>
      }
    >
      {sent ? (
        <Alert tone="success">
          If an account exists for <strong className="break-all">{email.trim()}</strong>, a reset link is on its way. It
          works once and expires after a while.
        </Alert>
      ) : (
        <form onSubmit={submit} noValidate className="space-y-4">
          <TextField label="Email" type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
          {error && <Alert>{error}</Alert>}
          <button type="submit" className={btn.primary} disabled={busy}>
            {busy ? 'Sending…' : 'Send reset link'}
          </button>
        </form>
      )}
    </AuthLayout>
  );
}
