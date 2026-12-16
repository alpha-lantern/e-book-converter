import { useId, useState, type FormEvent } from 'react';
import { Alert } from '../components/Alert';
import { TextAreaField, TextField } from '../components/Field';
import { Tabs } from '../components/Tabs';
import type { BookDetails, CodexBackend, EditableBookFields } from '../data/backend';
import { btn, cx } from '../shared/ui';

const SEO_TITLE_TARGET = 60;
const SEO_DESC_TARGET = 160;

export function parseTags(text: string): string[] {
  const seen = new Set<string>();
  for (const raw of text.split(',')) {
    const t = raw.trim().slice(0, 50);
    if (t) seen.add(t);
  }
  return [...seen].slice(0, 20);
}

const nullIfBlank = (s: string) => (s.trim() ? s.trim() : null);

interface Props {
  backend: CodexBackend;
  book: BookDetails;
  onBookChange(book: BookDetails): void;
}

/** Right panel: book details, SEO and the AI enhancer consent. */
export function BookSettings(props: Props) {
  return (
    <Tabs
      label="Book settings"
      tabs={[
        { id: 'details', label: 'Details', panel: <DetailsForm {...props} /> },
        { id: 'seo', label: 'SEO', panel: <SeoForm {...props} /> },
        { id: 'ai', label: 'AI enhancer', panel: <EnhancerPanel {...props} /> },
      ]}
    />
  );
}

function useSave({ backend, book, onBookChange }: Props) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  async function save(fields: EditableBookFields, okText: string) {
    setBusy(true);
    setMessage(null);
    try {
      onBookChange(await backend.updateBook(book.id, fields));
      setMessage({ tone: 'success', text: okText });
      return true;
    } catch {
      setMessage({ tone: 'error', text: 'Your changes could not be saved. Try again.' });
      return false;
    } finally {
      setBusy(false);
    }
  }
  return { busy, message, save };
}

function DetailsForm(props: Props) {
  const { book } = props;
  const [title, setTitle] = useState(book.title);
  const [author, setAuthor] = useState(book.author ?? '');
  const [description, setDescription] = useState(book.description ?? '');
  const [titleError, setTitleError] = useState<string | null>(null);
  const { busy, message, save } = useSave(props);

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!title.trim()) return setTitleError('Enter a title.');
    setTitleError(null);
    void save({ title: title.trim(), author: nullIfBlank(author), description: nullIfBlank(description) }, 'Book details updated.');
  }

  return (
    <form onSubmit={submit} noValidate className="space-y-4">
      <TextField label="Title" value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} error={titleError} required />
      <TextField label="Author" value={author} maxLength={200} onChange={(e) => setAuthor(e.target.value)} />
      <TextAreaField label="Description" value={description} maxLength={2000} onChange={(e) => setDescription(e.target.value)} hint="Shown on the book’s cover page." />
      {message && <Alert tone={message.tone}>{message.text}</Alert>}
      <button type="submit" className={btn.primary} disabled={busy}>
        {busy ? 'Updating…' : 'Update book details'}
      </button>
    </form>
  );
}

function Counter({ value, target }: { value: string; target: number }) {
  const over = value.length > target;
  return (
    <span className={cx(over && 'font-semibold text-amber-900')}>
      {value.length} / {target} characters{over ? ' — search engines may shorten it' : ''}
    </span>
  );
}

function SeoForm(props: Props) {
  const { book } = props;
  const [seoTitle, setSeoTitle] = useState(book.seoTitle ?? '');
  const [seoDescription, setSeoDescription] = useState(book.seoDescription ?? '');
  const [tags, setTags] = useState(book.seoTags.join(', '));
  const { busy, message, save } = useSave(props);

  function submit(e: FormEvent) {
    e.preventDefault();
    void save(
      { seoTitle: nullIfBlank(seoTitle), seoDescription: nullIfBlank(seoDescription), seoTags: parseTags(tags) },
      'SEO settings updated.',
    );
  }

  return (
    <form onSubmit={submit} noValidate className="space-y-4">
      <p className="text-sm text-slate-600">
        Used when the book is published. While Codex is in preview, books are hidden from search engines.
      </p>
      <TextField
        label="Search title"
        value={seoTitle}
        maxLength={200}
        placeholder={book.title}
        onChange={(e) => setSeoTitle(e.target.value)}
        hint={<Counter value={seoTitle} target={SEO_TITLE_TARGET} />}
      />
      <TextAreaField
        label="Search description"
        value={seoDescription}
        maxLength={1000}
        onChange={(e) => setSeoDescription(e.target.value)}
        hint={<Counter value={seoDescription} target={SEO_DESC_TARGET} />}
      />
      <TextField label="Keywords" value={tags} onChange={(e) => setTags(e.target.value)} hint="Separate with commas. Up to 20." />
      {message && <Alert tone={message.tone}>{message.text}</Alert>}
      <button type="submit" className={btn.primary} disabled={busy}>
        {busy ? 'Updating…' : 'Update SEO'}
      </button>
    </form>
  );
}

function EnhancerPanel(props: Props) {
  const { book } = props;
  const id = useId();
  const { busy, message, save } = useSave(props);
  const on = book.enhancerConsent;

  return (
    <div className="space-y-4">
      <div className="flex items-start gap-3">
        <button
          type="button"
          role="switch"
          id={id}
          aria-checked={on}
          aria-describedby={`${id}-desc`}
          disabled={busy}
          onClick={() =>
            void save({ enhancerConsent: !on }, !on ? 'AI enhancer turned on for this book.' : 'AI enhancer turned off for this book.')
          }
          className={cx(
            'relative mt-0.5 inline-flex h-7 w-12 shrink-0 items-center rounded-full border-2 border-transparent transition-colors motion-reduce:transition-none disabled:opacity-60',
            on ? 'bg-indigo-700' : 'bg-slate-400',
          )}
        >
          <span aria-hidden="true" className={cx('inline-block size-6 rounded-full bg-white shadow transition-transform motion-reduce:transition-none', on ? 'translate-x-5' : 'translate-x-0')} />
        </button>
        <div>
          <label htmlFor={id} className="font-semibold text-slate-900">
            Use the AI enhancer for this book
          </label>
          <p className="text-sm text-slate-700" aria-hidden="true">
            {on ? 'On' : 'Off'}
          </p>
        </div>
      </div>
      <div id={`${id}-desc`} className="space-y-2 border-l-4 border-slate-300 pl-3 text-sm text-slate-700">
        <p>
          Off by default, set for each book. When on, the next time this book is converted its <strong>text</strong> (not
          its images or your account details) is sent to <strong>Google Gemini</strong>, a third-party AI service, to
          detect headings, rejoin broken paragraphs and fix lists.
        </p>
        <p>
          During the preview Codex may use Gemini’s free tier, where Google may use the text it receives to improve its
          products. Leave this off for confidential or unpublished books.
        </p>
        <p>It takes effect when you convert the book again from your library. You can turn it off at any time.</p>
      </div>
      {message && <Alert tone={message.tone}>{message.text}</Alert>}
    </div>
  );
}
