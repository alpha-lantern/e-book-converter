import { useState, type FormEvent } from 'react';
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from 'react-router';
import { useAuth } from '../app/AuthContext';
import { useBackend } from '../app/BackendContext';
import { Alert } from '../components/Alert';
import { TextField } from '../components/Field';
import { PasswordField } from '../components/PasswordField';
import { MOCK_DEMO_USER } from '../data/mockUser';
import { btn } from '../shared/ui';
import { AuthLayout, authErrorText } from './AuthLayout';

export function SignIn() {
  const { backend, isMock } = useBackend();
  const { session } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [params] = useSearchParams();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const from = (location.state as { from?: string } | null)?.from ?? '/';

  if (session && !busy) return <Navigate to={from} replace />;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!email.trim() || !password) {
      setError('Enter your email and password.');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await backend.auth.signIn(email, password);
      navigate(from, { replace: true });
    } catch (err) {
      setError(authErrorText(err, 'Sign-in failed. Try again.'));
      setBusy(false);
    }
  }

  return (
    <AuthLayout
      title="Sign in to Codex"
      intro="Welcome back."
      footer={
        <>
          New to Codex?{' '}
          <Link to="/sign-up" className="font-semibold text-indigo-700 underline underline-offset-2">
            Create an account
          </Link>
        </>
      }
    >
      {params.get('confirmed') === '1' && (
        <Alert tone="success" className="mb-4">
          Your email is confirmed. Sign in to continue.
        </Alert>
      )}
      {params.get('reset') === '1' && (
        <Alert tone="success" className="mb-4">
          Your password was changed. Sign in with the new one.
        </Alert>
      )}
      {isMock && (
        <Alert tone="info" className="mb-4">
          Demo mode: sign in with <strong>{MOCK_DEMO_USER.email}</strong> and <strong>{MOCK_DEMO_USER.password}</strong>.
          Nothing leaves your browser.
        </Alert>
      )}
      <form onSubmit={submit} noValidate className="space-y-4">
        <TextField label="Email" type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
        <PasswordField label="Password" value={password} onChange={setPassword} autoComplete="current-password" />
        {error && <Alert>{error}</Alert>}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <button type="submit" className={btn.primary} disabled={busy}>
            {busy ? 'Signing in…' : 'Sign in'}
          </button>
          <Link to="/forgot-password" className={btn.link}>
            Forgot password?
          </Link>
        </div>
      </form>
    </AuthLayout>
  );
}
