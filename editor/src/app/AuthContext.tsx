import { createContext, useContext, useEffect, useState, type ReactNode } from 'react';
import type { Session } from '../data/backend';
import { useBackend } from './BackendContext';

interface AuthValue {
  session: Session | null;
  loading: boolean;
}

const Ctx = createContext<AuthValue>({ session: null, loading: true });

export function AuthProvider({ children }: { children: ReactNode }) {
  const { backend } = useBackend();
  const [state, setState] = useState<AuthValue>({ session: null, loading: true });

  useEffect(() => {
    let active = true;
    const off = backend.auth.onSessionChange((session) => {
      if (active) setState({ session, loading: false });
    });
    backend.auth
      .getSession()
      .then((session) => active && setState({ session, loading: false }))
      .catch(() => active && setState({ session: null, loading: false }));
    return () => {
      active = false;
      off();
    };
  }, [backend]);

  return <Ctx.Provider value={state}>{children}</Ctx.Provider>;
}

export const useAuth = () => useContext(Ctx);
