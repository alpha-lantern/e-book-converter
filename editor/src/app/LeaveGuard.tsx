import { createContext, useCallback, useContext, useEffect, useMemo, useRef, type ReactNode } from 'react';

/**
 * Resolves true when it is fine to leave the current screen (everything is
 * saved, or the user chose to discard), false to stay.
 */
export type LeaveCheck = () => Promise<boolean>;

interface LeaveGuardValue {
  /** Asks the active screen (if any) whether it may be left. */
  confirmLeave: LeaveCheck;
  /** A screen registers its check; returns the unregister function. */
  register(check: LeaveCheck): () => void;
}

const Ctx = createContext<LeaveGuardValue | null>(null);

/**
 * In-app leave guard. Links outside the editor (header) and sign-out ask
 * through this context before they act, so the user sees the editor's prompt
 * before anything changes (sign-out is not a navigation, so a router blocker
 * could not hold it). Browser back/forward and redirects are held by the
 * editor's useBlocker (the app runs in a data router), and closing the tab by
 * the canvas's beforeunload warning.
 */
export function LeaveGuardProvider({ children }: { children: ReactNode }) {
  const check = useRef<LeaveCheck | null>(null);
  const register = useCallback((fn: LeaveCheck) => {
    check.current = fn;
    return () => {
      if (check.current === fn) check.current = null;
    };
  }, []);
  const confirmLeave = useCallback(async () => (check.current ? check.current() : true), []);
  const value = useMemo(() => ({ confirmLeave, register }), [confirmLeave, register]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

const ALWAYS: LeaveGuardValue = { confirmLeave: async () => true, register: () => () => undefined };

export function useLeaveGuard(): LeaveGuardValue {
  return useContext(Ctx) ?? ALWAYS;
}

/** Registers `check` while the calling component is mounted. */
export function useLeaveCheck(check: LeaveCheck) {
  const { register } = useLeaveGuard();
  const latest = useRef(check);
  latest.current = check;
  useEffect(() => register(() => latest.current()), [register]);
}
