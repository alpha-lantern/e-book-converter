import { Link, Outlet, useNavigate } from 'react-router';
import { useAuth } from './AuthContext';
import { useBackend } from './BackendContext';
import { LeaveGuardProvider, useLeaveGuard } from './LeaveGuard';
import { btn } from '../shared/ui';

/** App frame: skip link, header, and the <main> landmark every screen renders into. */
export function Shell() {
  return (
    <LeaveGuardProvider>
      <Frame />
    </LeaveGuardProvider>
  );
}

function Frame() {
  const { backend, isMock } = useBackend();
  const { session } = useAuth();
  const navigate = useNavigate();
  const { confirmLeave } = useLeaveGuard();

  async function signOut() {
    // Signing out with an editor open would drop its pending save.
    if (!(await confirmLeave())) return;
    await backend.auth.signOut().catch(() => undefined);
    navigate('/sign-in', { replace: true });
  }

  async function goHome(e: React.MouseEvent<HTMLAnchorElement>) {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    if (await confirmLeave()) navigate('/');
  }

  return (
    <div className="flex min-h-dvh flex-col">
      <a href="#main" className="sr-only z-50 rounded bg-white px-3 py-2 font-semibold text-indigo-800 focus:not-sr-only focus:fixed focus:left-2 focus:top-2">
        Skip to content
      </a>
      <header className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-slate-200 bg-white px-4 py-2">
        <Link to="/" onClick={goHome} className="text-lg font-bold tracking-tight text-slate-900">
          Codex
        </Link>
        <span className="rounded bg-amber-100 px-2 py-0.5 text-xs font-semibold text-amber-900">Preview</span>
        {isMock && <span className="rounded bg-sky-100 px-2 py-0.5 text-xs font-semibold text-sky-900">Demo data</span>}
        <span className="grow" />
        {session && (
          <>
            <span className="hidden truncate text-sm text-slate-600 sm:inline" title={session.email}>
              {session.email}
            </span>
            <button type="button" className={btn.ghost} onClick={signOut}>
              Sign out
            </button>
          </>
        )}
      </header>
      <main id="main" tabIndex={-1} className="flex min-h-0 flex-1 flex-col focus:outline-none">
        <Outlet />
      </main>
    </div>
  );
}
