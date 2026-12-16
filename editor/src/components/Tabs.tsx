import { useId, useRef, useState, type ReactNode } from 'react';
import { cx } from '../shared/ui';

export interface TabDef {
  id: string;
  label: string;
  panel: ReactNode;
}

/** WAI-ARIA tabs with automatic activation (arrow keys, Home, End). */
export function Tabs({ tabs, label, initial }: { tabs: TabDef[]; label: string; initial?: string }) {
  const base = useId();
  const [active, setActive] = useState(initial ?? tabs[0]?.id);
  const refs = useRef<Record<string, HTMLButtonElement | null>>({});

  const move = (delta: number | 'first' | 'last') => {
    const i = tabs.findIndex((t) => t.id === active);
    const next =
      delta === 'first' ? 0 : delta === 'last' ? tabs.length - 1 : (i + delta + tabs.length) % tabs.length;
    const id = tabs[next].id;
    setActive(id);
    refs.current[id]?.focus();
  };

  return (
    <div>
      <div role="tablist" aria-label={label} className="flex gap-1 border-b border-slate-200">
        {tabs.map((t) => {
          const selected = t.id === active;
          return (
            <button
              key={t.id}
              ref={(el) => {
                refs.current[t.id] = el;
              }}
              type="button"
              role="tab"
              id={`${base}-tab-${t.id}`}
              aria-selected={selected}
              aria-controls={`${base}-panel-${t.id}`}
              tabIndex={selected ? 0 : -1}
              onClick={() => setActive(t.id)}
              onKeyDown={(e) => {
                if (e.key === 'ArrowRight') move(1);
                else if (e.key === 'ArrowLeft') move(-1);
                else if (e.key === 'Home') move('first');
                else if (e.key === 'End') move('last');
                else return;
                e.preventDefault();
              }}
              className={cx(
                '-mb-px min-h-11 border-b-2 px-3 py-2 text-sm font-semibold',
                selected ? 'border-indigo-700 text-indigo-800' : 'border-transparent text-slate-700 hover:text-slate-900',
              )}
            >
              {t.label}
            </button>
          );
        })}
      </div>
      {tabs.map((t) => (
        <div
          key={t.id}
          role="tabpanel"
          id={`${base}-panel-${t.id}`}
          aria-labelledby={`${base}-tab-${t.id}`}
          hidden={t.id !== active}
          tabIndex={0}
          className="pt-4"
        >
          {t.id === active && t.panel}
        </div>
      ))}
    </div>
  );
}
