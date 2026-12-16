import { useEffect, useId, useRef } from 'react';

export interface FindBarProps {
  id: string;
  query: string;
  replacement: string;
  caseSensitive: boolean;
  count: number;
  current: number;
  onQuery(v: string): void;
  onReplacement(v: string): void;
  onCaseSensitive(v: boolean): void;
  onStep(delta: number): void;
  onReplaceOne(): void;
  onReplaceAll(): void;
  onClose(): void;
}

const field = 'min-h-10 min-w-0 flex-1 basis-36 rounded-md border border-slate-400 bg-white px-2 text-sm text-slate-900';
const tool =
  'inline-flex min-h-10 items-center justify-center rounded-md border border-slate-300 bg-white px-3 text-sm font-semibold text-slate-900 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-50';

export function FindBar(p: FindBarProps) {
  const q = useId();
  const r = useId();
  const cs = useId();
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    input.current?.focus();
    input.current?.select();
  }, []);

  const status = !p.query ? 'Type to search' : p.count === 0 ? 'No matches' : `${p.current + 1} of ${p.count}`;

  return (
    <div
      id={p.id}
      role="search"
      aria-label="Find and replace"
      data-canvas-ignore-keys=""
      className="flex flex-wrap items-center gap-2 border-b border-slate-200 bg-slate-50 px-3 py-2"
      onKeyDown={(e) => {
        if (e.key === 'Escape') {
          e.preventDefault();
          p.onClose();
        }
      }}
    >
      <label htmlFor={q} className="sr-only">
        Find
      </label>
      <input
        ref={input}
        id={q}
        className={field}
        placeholder="Find in book"
        autoComplete="off"
        value={p.query}
        onChange={(e) => p.onQuery(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') {
            e.preventDefault();
            p.onStep(e.shiftKey ? -1 : 1);
          }
        }}
      />
      <label htmlFor={r} className="sr-only">
        Replace with
      </label>
      <input id={r} className={field} placeholder="Replace with" autoComplete="off" value={p.replacement} onChange={(e) => p.onReplacement(e.target.value)} />
      <label htmlFor={cs} className="inline-flex min-h-10 items-center gap-1.5 text-sm text-slate-900">
        <input id={cs} type="checkbox" checked={p.caseSensitive} onChange={(e) => p.onCaseSensitive(e.target.checked)} />
        Match case
      </label>
      <span className="min-w-24 text-sm text-slate-700" aria-live="polite" data-testid="find-count">
        {status}
      </span>
      <button type="button" className={tool} aria-label="Previous match" disabled={p.count === 0} onClick={() => p.onStep(-1)}>
        ↑
      </button>
      <button type="button" className={tool} aria-label="Next match" disabled={p.count === 0} onClick={() => p.onStep(1)}>
        ↓
      </button>
      <button type="button" className={tool} disabled={p.count === 0} onClick={p.onReplaceOne}>
        Replace
      </button>
      <button type="button" className={tool} disabled={p.count === 0} onClick={p.onReplaceAll}>
        Replace all
      </button>
      <button type="button" className={tool} aria-label="Close find and replace" onClick={p.onClose}>
        ✕
      </button>
    </div>
  );
}
