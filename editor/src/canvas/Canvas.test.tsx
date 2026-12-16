import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { onTestFinished } from 'vitest';
import userEvent from '@testing-library/user-event';
import type { CodexManifest } from '@codex/ui/types';
import type { LoadedManifest } from '../data/backend';
import { findManifestProblem } from '../data/manifestRules';
import { renderApp, testBackend } from '../test/render';
import { Canvas } from '.';
import { setSelectionOffsets } from './inline';

const BOX = { x0: 0, y0: 0, x1: 0, y1: 0 };

function manifest(): CodexManifest {
  return {
    version: '1.0',
    meta: { title: 'Test book', author: 'A', base_size: 12 },
    blocks: [
      { id: 'h1', type: 'h1', level: 1, content: 'Compost basics', bbox: BOX },
      { id: 'p1', type: 'p', content: 'Greens and **browns** matter.', bbox: BOX },
      { id: 'p2', type: 'p', content: 'Turn the heap weekly.', bbox: BOX },
      { id: 'p3', type: 'p', content: 'Secret draft note.', bbox: BOX, properties: { hidden: true } },
      { id: 'img', type: 'image', content: '', bbox: BOX, src: 'assets/heap.webp', alt: '' },
    ],
  };
}

async function setup(opts: { preview?: boolean; delay?: number } = {}) {
  const backend = testBackend({ signedIn: true });
  const bookId = backend.debug.seedIds.garden;
  const cur = await backend.getManifest(bookId);
  const first = await backend.saveManifest(bookId, cur.revision, manifest());
  const loaded: LoadedManifest = { version: first.version, revision: first.revision, assetPrefix: cur.assetPrefix, manifest: manifest() };
  const onSaved = vi.fn();
  const onSaveState = vi.fn();
  const onReload = vi.fn();
  const props = { backend, bookId, loaded, onSaved, onSaveState, onReload, autosaveDelayMs: opts.delay ?? 10 };
  const utils = render(<Canvas {...props} preview={opts.preview ?? false} />);
  const rerender = (preview: boolean) => utils.rerender(<Canvas {...props} preview={preview} />);
  const saved = async () => (await backend.getManifest(bookId)).manifest.blocks ?? [];
  return { backend, bookId, onSaved, onSaveState, onReload, rerender, saved, user: userEvent.setup() };
}

const editable = (name: string) => screen.getByRole('textbox', { name: `${name} text` });
const textOf = (id: string) => document.querySelector(`[data-editable-for="${id}"]`) as HTMLElement;
const wrapper = (id: string) => document.querySelector(`[data-block-id="${id}"]`) as HTMLElement;
const order = () => [...document.querySelectorAll('[data-block-id]')].map((e) => e.getAttribute('data-block-id'));
const live = () => screen.getByTestId('canvas-live').textContent?.replace(/​/g, '');

function caret(el: HTMLElement, start: number, end = start) {
  act(() => el.focus());
  setSelectionOffsets(el, start, end);
}

const focus = (el: HTMLElement) => act(() => el.focus());

describe('canvas', () => {
  it('renders blocks as labelled, editable text using the reader’s inline rendering', async () => {
    await setup();
    const p = textOf('p1');
    expect(p).toHaveAttribute('contenteditable', 'true');
    expect(p.innerHTML).toBe('Greens and <strong>browns</strong> matter.');
    expect(editable('Heading 1')).toHaveTextContent('Compost basics');
    expect(wrapper('p3')).toHaveAccessibleName('Paragraph, hidden from readers, 4 of 5');
    expect(screen.getByText('Hidden from readers')).toBeInTheDocument();
    expect(screen.getByText('Missing alt text')).toBeInTheDocument();
  });

  it('autosaves typed text and reports the save state', async () => {
    const t = await setup();
    const p = textOf('p2');
    caret(p, p.textContent!.length);
    await t.user.keyboard(' Then rest.');
    expect(p.textContent).toBe('Turn the heap weekly. Then rest.');
    await waitFor(async () => expect((await t.saved())[2].content).toBe('Turn the heap weekly. Then rest.'));
    expect(t.onSaved).toHaveBeenCalled();
    expect(t.onSaveState).toHaveBeenCalledWith({ kind: 'saving' });
    await waitFor(() => expect(t.onSaveState).toHaveBeenLastCalledWith(expect.objectContaining({ kind: 'saved' })));
  });

  it('splits with Enter and merges back with Backspace, undo and redo included', async () => {
    const t = await setup({ delay: 5000 });
    const p = textOf('p2');
    caret(p, 5); // "Turn |the heap weekly."
    fireEvent.keyDown(p, { key: 'Enter' });
    expect(order()).toHaveLength(6);
    const newId = order()[3] as string;
    expect(newId).toMatch(/^b-[A-Za-z0-9_-]{10}$/);
    expect(textOf('p2').textContent).toBe('Turn ');
    expect(textOf(newId).textContent).toBe('the heap weekly.');
    expect(document.activeElement).toBe(textOf(newId));

    caret(textOf(newId), 0);
    fireEvent.keyDown(textOf(newId), { key: 'Backspace' });
    expect(order()).toEqual(['h1', 'p1', 'p2', 'p3', 'img']);
    expect(textOf('p2').textContent).toBe('Turn the heap weekly.');

    await t.user.keyboard('{Control>}z{/Control}');
    expect(order()).toHaveLength(6);
    await t.user.keyboard('{Control>}z{/Control}');
    expect(order()).toEqual(['h1', 'p1', 'p2', 'p3', 'img']);
    expect(textOf('p2').textContent).toBe('Turn the heap weekly.');
    await t.user.keyboard('{Control>}{Shift>}z{/Shift}{/Control}');
    expect(order()).toHaveLength(6);
    expect(screen.getByRole('button', { name: 'Redo' })).toBeEnabled();
  });

  it('coalesces typing into one undo step', async () => {
    const t = await setup({ delay: 5000 });
    const p = textOf('p2');
    caret(p, 0);
    await t.user.keyboard('Now ');
    expect(p.textContent).toBe('Now Turn the heap weekly.');
    await t.user.click(screen.getByRole('button', { name: 'Undo' }));
    expect(textOf('p2').textContent).toBe('Turn the heap weekly.');
    expect(screen.getByRole('button', { name: 'Undo' })).toBeDisabled();
  });

  it('reorders with toolbar buttons and keyboard shortcuts, announcing moves', async () => {
    const t = await setup();
    focus(wrapper('p1'));
    await t.user.click(screen.getByRole('button', { name: 'Move down' }));
    expect(order()).toEqual(['h1', 'p2', 'p1', 'p3', 'img']);
    expect(live()).toBe('Moved to position 3 of 5');

    focus(wrapper('p1'));
    fireEvent.keyDown(wrapper('p1'), { key: 'ArrowUp', altKey: true, shiftKey: true });
    fireEvent.keyDown(wrapper('p1'), { key: 'ArrowUp', altKey: true, shiftKey: true });
    expect(order()).toEqual(['p1', 'h1', 'p2', 'p3', 'img']);
    expect(document.activeElement).toBe(wrapper('p1'));
    fireEvent.keyDown(wrapper('p1'), { key: 'ArrowUp', altKey: true, shiftKey: true });
    expect(live()).toBe('Already at the top');
    await waitFor(async () => expect((await t.saved()).map((b) => b.id)).toEqual(['p1', 'h1', 'p2', 'p3', 'img']));
  });

  it('picks a block up with Space for keyboard drag and drop, with announcements', async () => {
    // jsdom has no scrollIntoView; dnd-kit calls it when a keyboard drag starts.
    const had = 'scrollIntoView' in Element.prototype;
    if (!had) Element.prototype.scrollIntoView = () => undefined;
    onTestFinished(() => {
      if (!had) delete (Element.prototype as Partial<Element>).scrollIntoView;
    });
    await setup();
    focus(wrapper('p2'));
    fireEvent.keyDown(wrapper('p2'), { key: ' ', code: 'Space' });
    // jsdom lays everything out at 0,0, so dnd-kit at once reports the block "over" position 1
    // after its "Picked up" message; a real browser stays put until an arrow key is pressed.
    const region = await screen.findByText(/^(Picked up Paragraph, position 3 of 5|Paragraph is over position \d of 5)/);
    expect(region).toHaveAttribute('aria-live', 'assertive');
    fireEvent.keyDown(wrapper('p2'), { key: 'Escape', code: 'Escape' });
    expect(await screen.findByText(/Move cancelled. Paragraph is back at position 3 of 5/)).toBeInTheDocument();
    expect(order()).toEqual(['h1', 'p1', 'p2', 'p3', 'img']);
  });

  it('moves focus between blocks with the arrow keys (one tab stop for all blocks)', async () => {
    await setup();
    expect(wrapper('h1')).toHaveAttribute('tabindex', '0');
    expect(wrapper('p1')).toHaveAttribute('tabindex', '-1');
    focus(wrapper('h1'));
    fireEvent.keyDown(wrapper('h1'), { key: 'ArrowDown' });
    expect(document.activeElement).toBe(wrapper('p1'));
    fireEvent.keyDown(wrapper('p1'), { key: 'Enter' });
    expect(document.activeElement).toBe(textOf('p1'));
    fireEvent.keyDown(textOf('p1'), { key: 'Escape' });
    expect(document.activeElement).toBe(wrapper('p1'));
  });

  it('hides, deletes and changes the type of a block', async () => {
    const t = await setup();
    focus(wrapper('p2'));
    await t.user.click(screen.getByRole('button', { name: 'Hide from readers' }));
    expect(wrapper('p2')).toHaveAttribute('data-hidden', 'true');
    expect(screen.getByRole('button', { name: 'Hide from readers' })).toHaveAttribute('aria-pressed', 'true');

    await t.user.selectOptions(screen.getByLabelText('Block type'), 'h3');
    expect(editable('Heading 3')).toHaveTextContent('Turn the heap weekly.');

    focus(wrapper('p1'));
    fireEvent.keyDown(wrapper('p1'), { key: 'Delete' });
    expect(order()).toEqual(['h1', 'p2', 'p3', 'img']);
    expect(live()).toMatch(/Paragraph deleted/);
    await waitFor(async () => {
      const saved = await t.saved();
      expect(saved.map((b) => b.id)).toEqual(['h1', 'p2', 'p3', 'img']);
      expect(saved[1]).toMatchObject({ type: 'h3', level: 3, properties: { hidden: true } });
    });
  });

  it('applies bold and italic to the selection without execCommand', async () => {
    const exec = vi.fn();
    (document as unknown as { execCommand: unknown }).execCommand = exec;
    const t = await setup();
    const p = textOf('p2');
    caret(p, 0, 4);
    fireEvent.keyDown(p, { key: 'b', ctrlKey: true });
    expect(textOf('p2').innerHTML).toBe('<strong>Turn</strong> the heap weekly.');
    caret(textOf('p2'), 9, 13);
    fireEvent.keyDown(textOf('p2'), { key: 'i', metaKey: true });
    await waitFor(async () => expect((await t.saved())[2].content).toBe('**Turn** the *heap* weekly.'));
    expect(exec).not.toHaveBeenCalled();
  });

  it('adds links only with allowed URLs', async () => {
    const t = await setup();
    const p = textOf('p2');
    caret(p, 9, 13);
    fireEvent.keyDown(p, { key: 'k', ctrlKey: true });
    const dialog = screen.getByRole('dialog', { name: 'Add link' });
    const url = within(dialog).getByLabelText('Link address');
    await t.user.type(url, 'javascript:alert(1)');
    await t.user.click(within(dialog).getByRole('button', { name: 'Apply' }));
    expect(within(dialog).getByRole('alert')).toHaveTextContent(/https:\/\//);
    await t.user.clear(url);
    await t.user.type(url, 'example.com/heap');
    await t.user.click(within(dialog).getByRole('button', { name: 'Apply' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    const a = textOf('p2').querySelector('a');
    expect(a).toHaveAttribute('href', 'https://example.com/heap');
    expect(a).toHaveAttribute('rel', 'nofollow noopener noreferrer');
    await waitFor(async () => expect((await t.saved())[2].content).toBe('Turn the [heap](https://example.com/heap) weekly.'));
  });

  it('sanitizes pasted HTML to text plus the allowed formats', async () => {
    const t = await setup();
    const p = textOf('p2');
    caret(p, 0);
    fireEvent.paste(p, {
      clipboardData: {
        getData: (type: string) =>
          type === 'text/html'
            ? '<img src=x onerror="alert(1)"><b>Bold</b> <a href="javascript:alert(1)">bad</a> <script>alert(2)</script>'
            : 'Bold bad',
      },
    });
    expect(textOf('p2').querySelector('img, script')).toBeNull();
    await waitFor(async () => expect((await t.saved())[2].content).toBe('**Bold** badTurn the heap weekly.'));
  });

  it('turns markdown shortcuts at the start of a paragraph into block types', async () => {
    const t = await setup();
    const p = textOf('p2');
    caret(p, 0);
    await t.user.keyboard('## ');
    expect(editable('Heading 2')).toHaveTextContent('Turn the heap weekly.');
    expect(live()).toBe('Changed to Heading 2');
  });

  it('opens the / menu in an empty block', async () => {
    const t = await setup();
    const p = textOf('p2');
    caret(p, 0, p.textContent!.length);
    await t.user.keyboard('{Backspace}');
    expect(textOf('p2').textContent).toBe('');
    await t.user.keyboard('/');
    const menu = screen.getByRole('menu', { name: 'Block options' });
    await t.user.click(within(menu).getByRole('menuitem', { name: 'Numbered item' }));
    expect(editable('Numbered item')).toBeInTheDocument();
  });

  it('inserts a YouTube block from a link and stores only the video id', async () => {
    const t = await setup();
    await t.user.click(screen.getByRole('button', { name: '+ Add a block at the end' }));
    await t.user.click(screen.getByRole('menuitem', { name: 'YouTube video…' }));
    const dialog = screen.getByRole('dialog', { name: 'Insert a YouTube video' });
    await t.user.type(within(dialog).getByLabelText('YouTube link or video ID'), 'https://evil.example/watch?v=dQw4w9WgXcQ');
    await t.user.click(within(dialog).getByRole('button', { name: 'Insert' }));
    expect(within(dialog).getByRole('alert')).toHaveTextContent(/Only youtube.com/);
    const input = within(dialog).getByLabelText('YouTube link or video ID');
    await t.user.clear(input);
    await t.user.type(input, 'https://youtu.be/dQw4w9WgXcQ?si=x');
    await t.user.click(within(dialog).getByRole('button', { name: 'Insert' }));
    expect(screen.getByText('youtube.com/watch?v=dQw4w9WgXcQ')).toBeInTheDocument();
    await waitFor(async () => {
      const saved = await t.saved();
      expect(saved).toHaveLength(6);
      expect(saved[5]).toMatchObject({ type: 'widget', content: '', properties: { kind: 'youtube', video_id: 'dQw4w9WgXcQ' } });
    });
  });

  it('edits image alt text', async () => {
    const t = await setup();
    await t.user.type(screen.getByLabelText('Alt text'), 'A steaming heap');
    expect(screen.queryByText('Missing alt text')).not.toBeInTheDocument();
    await waitFor(async () => expect((await t.saved())[4].alt).toBe('A steaming heap'));
  });

  it('finds and replaces across the book as one undoable step', async () => {
    const t = await setup({ delay: 5000 });
    await t.user.click(screen.getByRole('button', { name: /Find/ }));
    const bar = screen.getByRole('search', { name: 'Find and replace' });
    await t.user.type(within(bar).getByLabelText('Find'), 'the');
    // "the heap" only; "Greens" etc. do not contain it; hidden blocks are searched too.
    expect(within(bar).getByTestId('find-count')).toHaveTextContent('1 of 1');
    await t.user.clear(within(bar).getByLabelText('Find'));
    await t.user.type(within(bar).getByLabelText('Find'), 'e');
    expect(within(bar).getByTestId('find-count')).toHaveTextContent('1 of 10');
    await t.user.click(within(bar).getByLabelText('Match case'));
    await t.user.clear(within(bar).getByLabelText('Find'));
    await t.user.type(within(bar).getByLabelText('Find'), 'heap');
    await t.user.type(within(bar).getByLabelText('Replace with'), 'pile');
    await t.user.click(within(bar).getByRole('button', { name: 'Replace all' }));
    expect(textOf('p2').textContent).toBe('Turn the pile weekly.');
    expect(within(bar).getByTestId('find-count')).toHaveTextContent('No matches');
    await t.user.click(screen.getByRole('button', { name: 'Undo' }));
    expect(textOf('p2').textContent).toBe('Turn the heap weekly.');
  });

  it('replaces one match at a time', async () => {
    const t = await setup();
    await t.user.click(screen.getByRole('button', { name: /Find/ }));
    const bar = screen.getByRole('search');
    await t.user.type(within(bar).getByLabelText('Find'), 'browns');
    await t.user.type(within(bar).getByLabelText('Replace with'), 'carbon');
    await t.user.click(within(bar).getByRole('button', { name: 'Replace' }));
    expect(textOf('p1').innerHTML).toBe('Greens and <strong>carbon</strong> matter.');
  });

  it('on a version conflict, tells the user, offers a reload and stops saving', async () => {
    const t = await setup();
    t.backend.debug.touchRevision(t.bookId);
    const before = await t.saved();
    const p = textOf('p2');
    caret(p, 0);
    await t.user.keyboard('X');
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/changed in another tab or window/);
    expect(await t.saved()).toEqual(before);
    await t.user.click(within(alert).getByRole('button', { name: 'Reload the latest version' }));
    expect(t.onReload).toHaveBeenCalled();
    expect(t.onSaveState).toHaveBeenLastCalledWith({ kind: 'error', message: expect.stringMatching(/changed elsewhere/) });
  });

  it('reports network errors with a retry button', async () => {
    const t = await setup();
    t.backend.debug.failNext('network');
    caret(textOf('p2'), 0);
    await t.user.keyboard('Y');
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/cannot reach the server/);
    await t.user.click(within(alert).getByRole('button', { name: 'Retry now' }));
    await waitFor(async () => expect((await t.saved())[2].content).toBe('YTurn the heap weekly.'));
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
  });

  it('previews like the reader: no editing UI, hidden blocks left out', async () => {
    const t = await setup();
    t.rerender(true);
    const article = screen.getByRole('article', { name: 'Book content' });
    expect(within(article).queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.queryByRole('toolbar')).not.toBeInTheDocument();
    expect(within(article).getByText('Turn the heap weekly.')).toBeInTheDocument();
    expect(within(article).queryByText('Secret draft note.')).not.toBeInTheDocument();
    // Edits survive toggling preview.
    t.rerender(false);
    expect(textOf('p3')).toHaveTextContent('Secret draft note.');
  });

  it('only ever saves manifests that pass the rules', async () => {
    const t = await setup();
    const p = textOf('p2');
    caret(p, 0, 4);
    fireEvent.keyDown(p, { key: 'Enter' });
    await act(async () => {
      fireEvent.keyDown(textOf(order()[3] as string), { key: 'Enter' });
    });
    await waitFor(async () => expect((await t.saved()).length).toBe(7));
    expect(findManifestProblem({ meta: { title: 'T', author: 'A', base_size: 1 }, blocks: await t.saved() })).toBeNull();
  });

  it('keeps editing state when a save creates a new version (no remount in the editor screen)', async () => {
    const user = userEvent.setup();
    const backend = testBackend({ signedIn: true });
    const versionsBefore = (await backend.listVersions(backend.debug.seedIds.garden)).length;
    renderApp(`/books/${backend.debug.seedIds.garden}`, backend);
    await screen.findByRole('button', { name: /^Version \d/ });
    const p = textOf('g-intro');
    caret(p, 0);
    await user.keyboard('Q');
    await waitFor(() => expect(screen.getByTestId('save-state')).toHaveTextContent(/Saved at/), { timeout: 4000 });
    expect((await backend.listVersions(backend.debug.seedIds.garden)).length).toBe(versionsBefore + 1);
    expect(textOf('g-intro')).toBe(p);
    expect(screen.getByRole('button', { name: 'Undo' })).toBeEnabled();
  });
});
