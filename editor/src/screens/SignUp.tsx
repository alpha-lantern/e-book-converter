import { useState, type FormEvent } from 'react';
import { Link, Navigate, useNavigate } from 'react-router';
import { useAuth } from '../app/AuthContext';
import { useBackend } from '../app/BackendContext';
import { Alert } from '../components/Alert';
import { TextField } from '../components/Field';
import { PasswordField } from '../components/PasswordField';
import { checkPassword } from '../shared/password';
import { btn } from '../shared/ui';
import { AuthLayout, authErrorText } from './AuthLayout';

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export function SignUp() {
  const { backend } = useBackend();
  const { session } = useAuth();
  const navigate = useNavigate();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [sentTo, setSentTo] = useState<string | null>(null);

  if (session && !busy) return <Navigate to="/" replace />;

  if (sentTo) {
    return (
      <AuthLayout title="Check your email">
        <p className="text-slate-800">
          We sent a confirmation link to <strong className="break-all">{sentTo}</strong>. Open it to activate your account,
          then sign in.
        </p>
        <p className="mt-3 text-sm text-slate-600">Not there after a few minutes? Check your spam folder.</p>
        <div className="mt-6 flex flex-wrap gap-3">
          <Link to="/sign-in" className={btn.primary}>
            Go to sign in
          </Link>
          <button type="button" className={btn.secondary} onClick={() => setSentTo(null)}>
            Use a different email
          </button>
        </div>
      </AuthLayout>
    );
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (!EMAIL_RE.test(email.trim())) return setError('Enter a valid email address.');
    const check = checkPassword(password, email);
    if (!check.ok) return setError(`Choose a stronger password. ${check.problems.join(' ')}`);
    if (password !== confirm) return setError('The two passwords do not match.');
    setBusy(true);
    try {
      const result = await backend.auth.signUp(email, password);
      if (result === 'confirm_email') {
        setSentTo(email.trim());
        setBusy(false);
      } else {
        navigate('/', { replace: true });
      }
    } catch (err) {
      setError(authErrorText(err, 'Your account could not be created. Try again.'));
      setBusy(false);
    }
  }

  return (
    <AuthLayout
      title="Create your Codex account"
      intro="Turn your PDFs into web books you can edit and share."
      footer={
        <>
          Already have an account?{' '}
          <Link to="/sign-in" className="font-semibold text-indigo-700 underline underline-offset-2">
            Sign in
          </Link>
        </>
      }
    >
      <form onSubmit={submit} noValidate className="space-y-4">
        <TextField label="Email" type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
        <PasswordField label="Password" value={password} onChange={setPassword} autoComplete="new-password" showStrength email={email} />
        <PasswordField label="Confirm password" value={confirm} onChange={setConfirm} autoComplete="new-password" />
        {error && <Alert>{error}</Alert>}
        <button type="submit" className={btn.primary} disabled={busy}>
          {busy ? 'Creating account…' : 'Create account'}
        </button>
      </form>
    </AuthLayout>
  );
}
