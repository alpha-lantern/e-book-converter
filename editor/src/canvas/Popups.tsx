/** Menu and form dialog used by the canvas (slash menu, insert menu, link and video dialogs). */
import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { btn, cx } from '../shared/ui';

export interface MenuItem {
  label: string;
  onSelect(): void;
  /** Starts a new group with this heading. */
  group?: string;
}

export interface MenuProps {
  label: string;
  items: MenuItem[];
  anchor: HTMLElement | null;
  /** `refocus`: give focus back to the opener (Escape), not on a selection. */
  onClose(refocus: boolean): void;
}

/** Popup menu: arrow keys, Home/End, Enter, Escape. Focus moves into it on open. */
export function Menu({ label, items, anchor, onClose }: MenuProps) {
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ top: number; left: number }>({ top: 0, left: 0 });

  useLayoutEffect(() => {
    const r = anchor?.getBoundingClientRect();
    if (r) setPos({ top: Math.min(r.bottom + 4, window.innerHeight - 40), left: Math.max(8, Math.min(r.left, window.innerWidth - 260)) });
    ref.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
  }, [anchor]);

  useEffect(() => {
    const onDown = (e: PointerEvent) => {
      if (!ref.current?.contains(e.target as Node)) onClose(false);
    };
    document.addEventListener('pointerdown', onDown, true);
    return () => document.removeEventListener('pointerdown', onDown, true);
  }, [onClose]);

  const onKeyDown = (e: React.KeyboardEvent) => {
    const all = [...(ref.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])];
    const i = all.indexOf(document.activeElement as HTMLElement);
    const go = (n: number) => all[(n + all.length) % all.length]?.focus();
    if (e.key === 'ArrowDown') go(i + 1);
    else if (e.key === 'ArrowUp') go(i - 1);
    else if (e.key === 'Home') go(0);
    else if (e.key === 'End') go(all.length - 1);
    else if (e.key === 'Escape') onClose(true);
    else if (e.key === 'Tab') onClose(true);
    else return;
    e.preventDefault();
    e.stopPropagation();
  };

  return createPortal(
    <div
      ref={ref}
      role="menu"
      aria-label={label}
      data-canvas-ignore-keys=""
      onKeyDown={onKeyDown}
      style={{ top: pos.top, left: pos.left }}
      className="fixed z-50 max-h-[60vh] w-64 overflow-auto rounded-md border border-slate-300 bg-white py-1 shadow-lg"
    >
      {items.map((item, i) => (
        <div key={i} role="none">
          {item.group && (
            <div role="presentation" className="px-3 pt-2 pb-1 text-xs font-bold uppercase tracking-wide text-slate-600">
              {item.group}
            </div>
          )}
          <button
            type="button"
            role="menuitem"
            tabIndex={-1}
            className="block w-full px-3 py-2 text-left text-sm text-slate-900 hover:bg-slate-100 focus:bg-indigo-50"
            onClick={() => {
              onClose(false);
              item.onSelect();
            }}
          >
            {item.label}
          </button>
        </div>
      ))}
    </div>,
    document.body,
  );
}

export interface FormDialogProps {
  title: string;
  submitLabel: string;
  children: ReactNode;
  extraActions?: ReactNode;
  onSubmit(): void;
  onCancel(): void;
}

/** Small modal form: focus starts on the first field, Tab stays inside, Escape cancels. */
export function FormDialog({ title, submitLabel, children, extraActions, onSubmit, onCancel }: FormDialogProps) {
  const titleId = useId();
  const panel = useRef<HTMLFormElement>(null);

  useEffect(() => {
    panel.current?.querySelector<HTMLElement>('input, textarea, select, button')?.focus();
  }, []);

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      onCancel();
      return;
    }
    if (e.key !== 'Tab' || !panel.current) return;
    const items = [...panel.current.querySelectorAll<HTMLElement>('button:not([disabled]), input:not([disabled])')];
    const first = items[0];
    const last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last?.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first?.focus();
    }
  };

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-end justify-center bg-slate-900/40 p-4 sm:items-center"
      data-canvas-ignore-keys=""
      onKeyDown={onKeyDown}
    >
      <form
        ref={panel}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        noValidate
        className="w-full max-w-md rounded-lg bg-white p-5 shadow-xl"
        onSubmit={(e) => {
          e.preventDefault();
          onSubmit();
        }}
      >
        <h2 id={titleId} className="text-lg font-bold text-slate-900">
          {title}
        </h2>
        <div className="mt-3 space-y-3">{children}</div>
        <div className="mt-5 flex flex-wrap justify-end gap-2">
          {extraActions}
          <button type="button" className={btn.secondary} onClick={onCancel}>
            Cancel
          </button>
          <button type="submit" className={btn.primary}>
            {submitLabel}
          </button>
        </div>
      </form>
    </div>,
    document.body,
  );
}

export function TextField({
  label,
  value,
  onChange,
  error,
  hint,
  maxLength,
  inputMode,
  placeholder,
}: {
  label: string;
  value: string;
  onChange(v: string): void;
  error?: string | null;
  hint?: string;
  maxLength?: number;
  inputMode?: 'url' | 'text';
  placeholder?: string;
}) {
  const id = useId();
  const errId = `${id}-err`;
  const hintId = `${id}-hint`;
  return (
    <div>
      <label htmlFor={id} className="block text-sm font-semibold text-slate-900">
        {label}
      </label>
      <input
        id={id}
        type="text"
        value={value}
        maxLength={maxLength}
        inputMode={inputMode}
        placeholder={placeholder}
        autoComplete="off"
        spellCheck={false}
        aria-invalid={error ? true : undefined}
        aria-describedby={cx(error && errId, hint && hintId) || undefined}
        onChange={(e) => onChange(e.target.value)}
        className="mt-1 block w-full rounded-md border border-slate-400 bg-white px-3 py-2 text-base text-slate-900 aria-[invalid=true]:border-red-700"
      />
      {hint && (
        <p id={hintId} className="mt-1 text-sm text-slate-600">
          {hint}
        </p>
      )}
      {error && (
        <p id={errId} role="alert" className="mt-1 text-sm font-semibold text-red-800">
          {error}
        </p>
      )}
    </div>
  );
}
