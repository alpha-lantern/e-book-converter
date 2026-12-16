import { useState, type FormEvent } from 'react';
import { Link, useNavigate } from 'react-router';
import { useAuth } from '../app/AuthContext';
import { useBackend } from '../app/BackendContext';
import { Alert } from '../components/Alert';
import { Loading } from '../components/Loading';
import { PasswordField } from '../components/PasswordField';
import { checkPassword } from '../shared/password';
import { btn } from '../shared/ui';
import { AuthLayout, authErrorText } from './AuthLayout';

/** Supabase puts link errors (e.g. otp_expired) in the URL hash or query. */
function linkError(): string | null {
  const raw = `${window.location.hash.replace(/^#/, '')}&${window.location.search.replace(/^\?/, '')}`;
  const p = new URLSearchParams(raw);
  return p.get('error_code') || p.get('error');
}

/** Landing page of a password-reset link. */
export function SetPassword() {
  const { backend } = useBackend();
  const { session, loading } = useAuth();
  const navigate = useNavigate();
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (loading) return <Loading label="Checking your link" />;

  if (!session || linkError()) {
    return (
      <AuthLayout title="This link has expired">
        <p className="text-slate-800">Password links work once and only for a limited time. Ask for a new one.</p>
        <Link to="/forgot-password" className={`${btn.primary} mt-6`}>
          Send a new link
        </Link>
      </AuthLayout>
    );
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    const check = checkPassword(password, session?.email);
    if (!check.ok) return setError(`Choose a stronger password. ${check.problems.join(' ')}`);
    if (password !== confirm) return setError('The two passwords do not match.');
    setBusy(true);
    try {
      await backend.auth.setPassword(password);
      navigate('/', { replace: true, state: { notice: 'Your new password is saved.' } });
    } catch (err) {
      setError(authErrorText(err, 'Your password could not be saved. Try again.'));
      setBusy(false);
    }
  }

  return (
    <AuthLayout title="Choose a new password" intro={<>For {session.email}</>}>
      <form onSubmit={submit} noValidate className="space-y-4">
        <PasswordField label="New password" value={password} onChange={setPassword} autoComplete="new-password" showStrength email={session.email} />
        <PasswordField label="Confirm new password" value={confirm} onChange={setConfirm} autoComplete="new-password" />
        {error && <Alert>{error}</Alert>}
        <button type="submit" className={btn.primary} disabled={busy}>
          {busy ? 'Saving…' : 'Save password'}
        </button>
      </form>
    </AuthLayout>
  );
}
