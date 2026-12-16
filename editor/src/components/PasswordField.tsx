import { useId, useState } from 'react';
import { checkPassword } from '../shared/password';
import { cx, hint, input, label as labelClass } from '../shared/ui';

interface Props {
  label: string;
  value: string;
  onChange(v: string): void;
  autoComplete: 'current-password' | 'new-password';
  /** Show the strength meter and rules (new passwords). */
  showStrength?: boolean;
  email?: string;
  error?: string | null;
}

const BAR = ['bg-red-700', 'bg-red-700', 'bg-amber-600', 'bg-green-700', 'bg-green-800'];

export function PasswordField({ label, value, onChange, autoComplete, showStrength, email, error }: Props) {
  const id = useId();
  const [visible, setVisible] = useState(false);
  const check = checkPassword(value, email);
  const strengthId = `${id}-strength`;
  const errId = `${id}-err`;
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className={labelClass}>
        {label}
      </label>
      <div className="flex gap-2">
        <input
          id={id}
          type={visible ? 'text' : 'password'}
          className={input}
          value={value}
          autoComplete={autoComplete}
          onChange={(e) => onChange(e.target.value)}
          aria-invalid={error ? true : undefined}
          aria-describedby={[showStrength ? strengthId : '', error ? errId : ''].filter(Boolean).join(' ') || undefined}
        />
        <button
          type="button"
          className="min-h-11 shrink-0 rounded-md border border-slate-300 px-3 text-sm font-semibold text-slate-800 hover:bg-slate-100"
          aria-pressed={visible}
          aria-label={visible ? `Hide ${label.toLowerCase()}` : `Show ${label.toLowerCase()}`}
          onClick={() => setVisible((v) => !v)}
        >
          {visible ? 'Hide' : 'Show'}
        </button>
      </div>
      {showStrength && (
        <div id={strengthId}>
          <div className="mt-2 grid grid-cols-4 gap-1" aria-hidden="true">
            {[1, 2, 3, 4].map((n) => (
              <span key={n} className={cx('h-1.5 rounded-full', value && check.score >= n ? BAR[check.score] : 'bg-slate-200')} />
            ))}
          </div>
          <p className={cx(hint, 'mt-1')} aria-live="polite">
            {value ? `Strength: ${check.label}` : 'At least 10 characters. A few unrelated words make a strong password.'}
          </p>
          {value && check.problems.length > 0 && (
            <ul className="mt-1 list-disc pl-5 text-sm text-slate-700">
              {check.problems.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      {error && (
        <p id={errId} className="text-sm font-medium text-red-800">
          {error}
        </p>
      )}
    </div>
  );
}
