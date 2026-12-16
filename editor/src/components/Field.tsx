import { useId, type InputHTMLAttributes, type ReactNode, type TextareaHTMLAttributes } from 'react';
import { cx, hint as hintClass, input, label as labelClass } from '../shared/ui';

interface Common {
  label: string;
  hint?: ReactNode;
  error?: string | null;
}

export function TextField({ label, hint, error, className, ...rest }: Common & InputHTMLAttributes<HTMLInputElement>) {
  const id = useId();
  const hintId = hint ? `${id}-hint` : undefined;
  const errId = error ? `${id}-err` : undefined;
  return (
    <div className={cx('space-y-1.5', className)}>
      <label htmlFor={id} className={labelClass}>
        {label}
      </label>
      <input
        id={id}
        className={input}
        aria-invalid={error ? true : undefined}
        aria-describedby={[hintId, errId].filter(Boolean).join(' ') || undefined}
        {...rest}
      />
      {hint && (
        <div id={hintId} className={hintClass}>
          {hint}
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

export function TextAreaField({ label, hint, error, className, ...rest }: Common & TextareaHTMLAttributes<HTMLTextAreaElement>) {
  const id = useId();
  const hintId = hint ? `${id}-hint` : undefined;
  return (
    <div className={cx('space-y-1.5', className)}>
      <label htmlFor={id} className={labelClass}>
        {label}
      </label>
      <textarea id={id} className={cx(input, 'min-h-24')} aria-describedby={hintId} aria-invalid={error ? true : undefined} {...rest} />
      {hint && (
        <div id={hintId} className={hintClass}>
          {hint}
        </div>
      )}
      {error && <p className="text-sm font-medium text-red-800">{error}</p>}
    </div>
  );
}
