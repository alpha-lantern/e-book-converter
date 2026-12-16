/** Shared class strings. Colours meet WCAG AA contrast on white. */
const base =
  'inline-flex items-center justify-center gap-2 rounded-md px-3.5 py-2 text-sm font-semibold min-h-11 sm:min-h-10 disabled:cursor-not-allowed disabled:opacity-60';

export const btn = {
  primary: `${base} bg-indigo-700 text-white hover:bg-indigo-800`,
  secondary: `${base} border border-slate-300 bg-white text-slate-900 hover:bg-slate-100`,
  danger: `${base} bg-red-700 text-white hover:bg-red-800`,
  ghost: `${base} text-slate-800 hover:bg-slate-100`,
  link: 'font-semibold text-indigo-700 underline underline-offset-2 hover:text-indigo-900',
};

export const input =
  'block w-full rounded-md border border-slate-400 bg-white px-3 py-2 text-base text-slate-900 placeholder:text-slate-500 aria-[invalid=true]:border-red-700';

export const label = 'block text-sm font-semibold text-slate-900';
export const hint = 'text-sm text-slate-600';
export const card = 'rounded-lg border border-slate-200 bg-white p-5 shadow-sm';

export function cx(...classes: Array<string | false | null | undefined>): string {
  return classes.filter(Boolean).join(' ');
}
