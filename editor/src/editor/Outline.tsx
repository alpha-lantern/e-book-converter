import type { CodexBlock } from '@codex/ui/types';
import { cx } from '../shared/ui';

const HEADING = /^h([1-6])$/;

export interface OutlineItem {
  id: string;
  level: number;
  text: string;
}

/** Plain text of a heading (inline markdown markers removed). */
function plain(content: string): string {
  return content
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\*{1,3}([^*]+)\*{1,3}/g, '$1')
    .trim();
}

export function outlineOf(blocks: CodexBlock[]): OutlineItem[] {
  const out: OutlineItem[] = [];
  for (const b of blocks) {
    const m = HEADING.exec(b.type);
    if (m && b.id && b.content.trim()) out.push({ id: b.id, level: Number(m[1]), text: plain(b.content) });
  }
  return out;
}

/** Moves to a block in the canvas and gives it focus for keyboard and screen-reader users. */
export function jumpToBlock(id: string) {
  const el = document.querySelector<HTMLElement>(`[data-block-id="${CSS.escape(id)}"]`);
  if (!el) return;
  if (!el.hasAttribute('tabindex')) el.setAttribute('tabindex', '-1');
  el.scrollIntoView?.({ block: 'start', behavior: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
  el.focus({ preventScroll: true });
}

export function Outline({ blocks, onNavigate }: { blocks: CodexBlock[]; onNavigate?(): void }) {
  const items = outlineOf(blocks);
  const min = items.reduce((m, i) => Math.min(m, i.level), 6);
  return (
    <nav aria-label="Outline">
      <h2 className="px-1 text-sm font-bold uppercase tracking-wide text-slate-700">Outline</h2>
      {items.length === 0 ? (
        <p className="mt-2 px-1 text-sm text-slate-600">No headings yet.</p>
      ) : (
        <ul className="mt-2 space-y-0.5">
          {items.map((item) => (
            <li key={item.id} style={{ paddingLeft: `${(item.level - min) * 0.75}rem` }}>
              <button
                type="button"
                className={cx(
                  'w-full rounded px-2 py-1.5 text-left text-sm hover:bg-slate-100',
                  item.level === min ? 'font-semibold text-slate-900' : 'text-slate-700',
                )}
                onClick={() => {
                  jumpToBlock(item.id);
                  onNavigate?.();
                }}
              >
                {item.text}
              </button>
            </li>
          ))}
        </ul>
      )}
    </nav>
  );
}
