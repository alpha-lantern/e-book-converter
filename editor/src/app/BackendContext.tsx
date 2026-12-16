import { createContext, useContext, type ReactNode } from 'react';
import type { CodexBackend } from '../data/backend';

interface BackendValue {
  backend: CodexBackend;
  /** True when running on the in-memory demo backend. */
  isMock: boolean;
}

const Ctx = createContext<BackendValue | null>(null);

export function BackendProvider({ backend, isMock = false, children }: BackendValue & { children: ReactNode }) {
  return <Ctx.Provider value={{ backend, isMock }}>{children}</Ctx.Provider>;
}

export function useBackend(): BackendValue {
  const v = useContext(Ctx);
  if (!v) throw new Error('useBackend outside BackendProvider');
  return v;
}
