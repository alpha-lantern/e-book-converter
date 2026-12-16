import { useEffect, useRef, type ReactNode } from 'react';
import { card } from '../shared/ui';

/** Centered card used by the sign-in, sign-up and password screens. */
export function AuthLayout({ title, intro, children, footer }: { title: string; intro?: ReactNode; children: ReactNode; footer?: ReactNode }) {
  const h1 = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    document.title = `${title} · Codex`;
    h1.current?.focus();
  }, [title]);
  return (
    <div className="mx-auto w-full max-w-md px-4 py-10 sm:py-16">
      <div className={card}>
        <h1 ref={h1} tabIndex={-1} className="text-2xl font-bold text-slate-900 focus:outline-none">
          {title}
        </h1>
        {intro && <div className="mt-1 text-slate-600">{intro}</div>}
        <div className="mt-6">{children}</div>
      </div>
      {footer && <div className="mt-4 text-center text-sm text-slate-700">{footer}</div>}
    </div>
  );
}

/** Message to show for a failed auth call. */
export function authErrorText(err: unknown, fallback: string): string {
  const e = err as { code?: string; detail?: string; message?: string };
  if (e?.detail) return e.detail;
  switch (e?.code) {
    case 'not_authenticated':
      return 'That email and password do not match an account.';
    case 'rate_limited':
      return 'Too many attempts. Wait a minute and try again.';
    case 'network':
      return 'Could not reach Codex. Check your connection and try again.';
    default:
      return fallback;
  }
}
