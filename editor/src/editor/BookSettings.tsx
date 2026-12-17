import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { Alert } from '../components/Alert';
import { TextAreaField, TextField } from '../components/Field';
import { Tabs } from '../components/Tabs';
import { BackendError, type BookDetails, type CodexBackend, type EditableBookFields } from '../data/backend';
import { COVER_INPUT_ACCEPT, prepareCoverFiles } from '../data/coverFiles';
import { isInvalidSlugError, slugProblem } from '../data/publishRules';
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

/** Right panel: book details and address, SEO, cover and the AI enhancer consent. */
export function BookSettings(props: Props) {
  return (
    <Tabs
      label="Book settings"
      tabs={[
        {
          id: 'details',
          label: 'Details',
          panel: (
            <div className="space-y-6">
              <DetailsForm {...props} />
              <SlugForm {...props} />
            </div>
          ),
        },
        { id: 'seo', label: 'SEO', panel: <SeoForm {...props} /> },
        { id: 'cover', label: 'Cover', panel: <CoverPanel {...props} /> },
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

function SlugForm({ backend, book, onBookChange }: Props) {
  const [slug, setSlug] = useState(book.slug);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const published = book.publication !== null || book.isPublished;

  // A publish or unpublish elsewhere on the page resets an unsaved draft.
  // Only on a change: resetting on mount could overwrite what is being typed.
  const seen = useRef({ slug: book.slug, published });
  useEffect(() => {
    if (seen.current.slug === book.slug && seen.current.published === published) return;
    seen.current = { slug: book.slug, published };
    setSlug(book.slug);
    setError(null);
  }, [book.slug, published]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (published) return;
    const value = slug.trim();
    const problem = slugProblem(value);
    setMessage(null);
    if (problem) return setError(problem);
    if (value === book.slug) return setError(null);
    setError(null);
    setBusy(true);
    try {
      onBookChange(await backend.updateBook(book.id, { slug: value }));
      setMessage({ tone: 'success', text: 'Web address updated.' });
    } catch (err) {
      if (err instanceof BackendError && err.code === 'slug_taken') setError('Another book already uses this address. Choose another one.');
      else if (err instanceof BackendError && err.code === 'not_allowed') setError('Unpublish the book before changing its address.');
      else if (isInvalidSlugError(err)) setError(err.detail ?? 'Use lowercase letters, digits and single hyphens.');
      else setMessage({ tone: 'error', text: 'The address could not be saved. Try again.' });
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} noValidate className="space-y-4 border-t border-slate-200 pt-4">
      <TextField
        label="Web address"
        value={slug}
        maxLength={200}
        readOnly={published}
        spellCheck={false}
        autoCapitalize="none"
        autoComplete="off"
        onChange={(e) => setSlug(e.target.value)}
        error={error}
        hint={
          published ? (
            <>
              The book is published at <code>/b/{book.slug}</code>. Unpublish it to change the address; the current
              link would stop working.
            </>
          ) : (
            <>
              The book’s link when published: <code>/b/{slug.trim() || '…'}</code>. Lowercase letters, digits and single
              hyphens.
            </>
          )
        }
      />
      {message && <Alert tone={message.tone}>{message.text}</Alert>}
      {!published && (
        <button type="submit" className={btn.secondary} disabled={busy}>
          {busy ? 'Updating…' : 'Update address'}
        </button>
      )}
    </form>
  );
}

const COVER_SOURCE_TEXT: Record<BookDetails['coverSource'], string> = {
  custom: 'Your uploaded cover.',
  parsed: 'The first page of the PDF.',
  none: 'No cover yet. Upload an image, or convert the book again to use its first page.',
};

function CoverPanel({ backend, book, onBookChange }: Props) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState<'upload' | 'reset' | null>(null);
  const [message, setMessage] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  const [broken, setBroken] = useState(false);

  useEffect(() => setBroken(false), [book.coverUrl]);

  async function onFile(file: File | undefined) {
    if (input.current) input.current.value = '';
    if (!file) return;
    setBusy('upload');
    setMessage(null);
    try {
      const files = await prepareCoverFiles(file);
      onBookChange(await backend.uploadCover(book.id, files));
      setMessage({ tone: 'success', text: 'Cover updated.' });
    } catch (err) {
      setMessage({
        tone: 'error',
        text:
          err instanceof BackendError && err.detail
            ? err.detail
            : err instanceof BackendError && err.code === 'network'
              ? 'Could not reach Codex. Check your connection and try again.'
              : 'The cover could not be uploaded. Try again.',
      });
    } finally {
      setBusy(null);
    }
  }

  async function reset() {
    setBusy('reset');
    setMessage(null);
    try {
      const next = await backend.resetCover(book.id);
      onBookChange(next);
      setMessage({
        tone: 'success',
        text: next.coverSource === 'parsed' ? 'The first page of the PDF is the cover again.' : 'The uploaded cover was removed.',
      });
    } catch {
      setMessage({ tone: 'error', text: 'The cover could not be changed. Try again.' });
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex items-start gap-4">
        {book.coverUrl && !broken ? (
          <img
            src={book.coverUrl}
            alt={`Cover of ${book.title}`}
            onError={() => setBroken(true)}
            className="h-40 w-28 shrink-0 rounded border border-slate-200 bg-white object-contain"
          />
        ) : (
          <div
            role="img"
            aria-label="No cover"
            className="flex h-40 w-28 shrink-0 items-center justify-center rounded border border-dashed border-slate-300 bg-slate-100 text-center text-xs text-slate-600"
          >
            No cover
          </div>
        )}
        <p className="text-sm text-slate-800">{COVER_SOURCE_TEXT[book.coverSource]}</p>
      </div>
      <input
        ref={input}
        id={`${id}-file`}
        type="file"
        accept={COVER_INPUT_ACCEPT}
        className="sr-only"
        tabIndex={-1}
        aria-label="Cover image file"
        onChange={(e) => void onFile(e.target.files?.[0])}
      />
      <p id={`${id}-hint`} className="text-sm text-slate-600">
        PNG, JPEG or WebP, up to 10 MB. Codex redraws the image, which removes hidden data such as camera details and
        location. A published book keeps its old cover until you update it.
      </p>
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className={btn.primary}
          disabled={busy !== null}
          aria-describedby={`${id}-hint`}
          onClick={() => input.current?.click()}
        >
          {busy === 'upload' ? 'Uploading…' : 'Upload cover'}
        </button>
        {book.coverSource === 'custom' && (
          <button type="button" className={btn.secondary} disabled={busy !== null} onClick={() => void reset()}>
            {busy === 'reset' ? 'Working…' : 'Use first page'}
          </button>
        )}
      </div>
      {message && <Alert tone={message.tone}>{message.text}</Alert>}
    </div>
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
