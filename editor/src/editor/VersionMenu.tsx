import { useEffect, useId, useRef, useState } from 'react';
import type { VersionInfo } from '../data/backend';
import { btn, cx } from '../shared/ui';

const SOURCE_LABEL: Record<VersionInfo['source'], string> = {
  parse: 'Converted from PDF',
  edit: 'Edited',
  revert: 'Restored',
};

const when = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });

/** Disclosure listing the book's versions; each non-current one can be restored. */
export function VersionMenu({
  versions,
  current,
  onRestore,
}: {
  versions: VersionInfo[];
  current: number;
  onRestore(version: VersionInfo): void;
}) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!root.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  return (
    <div
      ref={root}
      className="relative"
      onKeyDown={(e) => {
        if (e.key === 'Escape' && open) {
          setOpen(false);
          button.current?.focus();
        }
      }}
    >
      <button
        ref={button}
        type="button"
        className={btn.secondary}
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen((v) => !v)}
      >
        Version {current}
        <span aria-hidden="true">▾</span>
      </button>
      {open && (
        <div id={panelId} className="absolute left-0 z-30 mt-1 w-[min(22rem,calc(100vw-2rem))] rounded-lg border border-slate-200 bg-white p-2 shadow-lg">
          <h2 className="px-2 py-1 text-sm font-bold text-slate-900">Version history</h2>
          <ul className="max-h-80 overflow-auto">
            {versions.map((v) => (
              <li key={v.version} className={cx('flex items-center gap-2 rounded px-2 py-2', v.isCurrent && 'bg-slate-100')}>
                <div className="grow text-sm">
                  <p className="font-semibold text-slate-900">
                    Version {v.version} · {SOURCE_LABEL[v.source]}
                  </p>
                  <p className="text-slate-600">{when(v.updatedAt)}</p>
                </div>
                {v.isCurrent ? (
                  <span className="text-sm font-semibold text-slate-700">Current</span>
                ) : (
                  <button
                    type="button"
                    className={btn.secondary}
                    aria-label={`Restore version ${v.version}`}
                    onClick={() => {
                      setOpen(false);
                      onRestore(v);
                    }}
                  >
                    Restore
                  </button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
