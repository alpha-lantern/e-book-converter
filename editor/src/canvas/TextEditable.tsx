import { memo, useEffect, useLayoutEffect, useRef } from 'react';
import { domToRuns, getSelectionOffsets, renderInto, runsToMarkdown, setSelectionOffsets, textLength } from './inline';

export interface TextEditableProps {
  id: string;
  content: string;
  label: string;
  placeholder: string;
  className: string;
  register(id: string, el: HTMLElement | null): void;
  /** The DOM changed (typing, cut, IME). `md` is what the DOM now holds. */
  onText(id: string, md: string, el: HTMLElement): void;
  onKeyDown(e: React.KeyboardEvent<HTMLElement>, id: string, el: HTMLElement): void;
  onPaste(e: React.ClipboardEvent<HTMLElement>, id: string, el: HTMLElement): void;
  /** Enter / Shift+Enter from input methods that send no keydown (mobile keyboards). */
  onBreak(id: string, el: HTMLElement, soft: boolean): void;
}

// Browser formatting and history commands would bypass the manifest model.
const BLOCKED_INPUT = /^(format|history)|^insertFromDrop$|^insertFromPasteAsQuotation$|^insertLink$/;

/**
 * Uncontrolled contentEditable: React never renders its children. The DOM is
 * filled from `content` (through renderInlineMarkdown) only when `content`
 * differs from what this element last reported, so typing never resets the
 * caret, while undo, replace and formatting commands do re-render it.
 */
export const TextEditable = memo(function TextEditable(props: TextEditableProps) {
  const { id, content, label, placeholder, className } = props;
  const ref = useRef<HTMLDivElement>(null);
  const shown = useRef<string | null>(null);
  const latest = useRef(props);
  latest.current = props;

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || shown.current === content) return;
    const focused = el.ownerDocument.activeElement === el;
    const caret = focused ? getSelectionOffsets(el) : null;
    renderInto(el, content);
    shown.current = content;
    if (focused && caret) {
      const len = textLength(el);
      setSelectionOffsets(el, Math.min(caret.start, len), Math.min(caret.end, len));
    }
  }, [content]);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const onBeforeInput = (e: InputEvent) => {
      if (BLOCKED_INPUT.test(e.inputType)) {
        e.preventDefault();
        return;
      }
      if (e.inputType === 'insertParagraph' || e.inputType === 'insertLineBreak') {
        e.preventDefault();
        latest.current.onBreak(id, el, e.inputType === 'insertLineBreak');
      }
    };
    el.addEventListener('beforeinput', onBeforeInput);
    return () => el.removeEventListener('beforeinput', onBeforeInput);
  }, [id]);

  return (
    <div
      // A ref callback registers during commit, before the canvas's layout effect moves focus here.
      ref={(el) => {
        ref.current = el;
        latest.current.register(id, el);
      }}
      contentEditable
      suppressContentEditableWarning
      role="textbox"
      aria-multiline="true"
      aria-label={label}
      data-placeholder={placeholder}
      data-editable-for={id}
      spellCheck
      tabIndex={-1}
      className={`codex-editable ${className}`}
      onInput={(e) => {
        const el = e.currentTarget;
        const md = runsToMarkdown(domToRuns(el));
        shown.current = md;
        props.onText(id, md, el);
      }}
      onKeyDown={(e) => props.onKeyDown(e, id, e.currentTarget)}
      onPaste={(e) => props.onPaste(e, id, e.currentTarget)}
      onDrop={(e) => e.preventDefault()}
    />
  );
});
