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
 * In-app navigation guard. The app uses a declarative <BrowserRouter>, where
 * react-router's useBlocker is not available, so links outside the editor
 * (header, sign-out) ask through this context before they navigate. Browser
 * back/forward and closing the tab are covered by the canvas's unmount flush
 * and its beforeunload warning instead.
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
