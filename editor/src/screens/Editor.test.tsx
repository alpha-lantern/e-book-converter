import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { setSelectionOffsets } from '../canvas/inline';
import { renderApp, testBackend } from '../test/render';

async function openGarden(backend = testBackend({ signedIn: true })) {
  const utils = renderApp(`/books/${backend.debug.seedIds.garden}`, backend);
  await screen.findByRole('button', { name: /^Version \d/ });
  return utils;
}

describe('editor', () => {
  it('shows not found for unknown books', async () => {
    renderApp('/books/00000000-0000-4000-8000-000000000000');
    expect(await screen.findByRole('heading', { name: 'Book not found' })).toBeInTheDocument();
  });

  it('shows a not-ready message for a book still converting', async () => {
    const backend = testBackend({ signedIn: true });
    renderApp(`/books/${backend.debug.seedIds.processing}`, backend);
    expect(await screen.findByRole('heading', { name: /is not ready yet/ })).toBeInTheDocument();
  });

  it('renders the book and an outline of its headings', async () => {
    await openGarden();
    const content = screen.getByRole('article', { name: 'Book content' });
    expect(within(content).getByText('Plants that forgive')).toBeInTheDocument();
    const outline = screen.getByRole('navigation', { name: 'Outline' });
    const items = within(outline).getAllByRole('button').map((b) => b.textContent);
    expect(items).toEqual([
      'A Field Guide to Quiet Gardens',
      'Starting small',
      'Choosing a container',
      'Plants that forgive',
      'Herbs',
      'Shade lovers',
    ]);
  });

  it('jumps to a heading from the outline', async () => {
    const user = userEvent.setup();
    await openGarden();
    await user.click(within(screen.getByRole('navigation', { name: 'Outline' })).getByRole('button', { name: 'Herbs' }));
    expect(document.activeElement).toHaveAttribute('data-block-id', 'g-ch2-s1');
  });

  it('toggles preview', async () => {
    const user = userEvent.setup();
    await openGarden();
    const toggle = screen.getByRole('button', { name: 'Preview' });
    expect(toggle).toHaveAttribute('aria-pressed', 'false');
    await user.click(toggle);
    expect(screen.getByRole('button', { name: 'Back to editing' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('navigation', { name: 'Outline' })).not.toBeInTheDocument();
    expect(within(screen.getByRole('main')).getByText('Plants that forgive')).toBeInTheDocument();
  });

  it('lists versions and restores one as a new version', async () => {
    const user = userEvent.setup();
    const backend = testBackend({ signedIn: true });
    await openGarden(backend);
    await user.click(screen.getByRole('button', { name: /Version 2/ }));
    expect(screen.getByText('Version 2 · Edited')).toBeInTheDocument();
    expect(screen.getByText('Current')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Restore version 1' }));
    const dialog = screen.getByRole('dialog', { name: 'Restore version 1?' });
    await user.click(within(dialog).getByRole('button', { name: 'Restore' }));
    expect(await screen.findByText('Version 1 was restored as version 3.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Version 3/ })).toBeInTheDocument();
    expect(screen.getByText(/asks for \*\*little attention\*\*|little attention/)).toBeInTheDocument();
  });

  it('explains a conflict when the book changed elsewhere', async () => {
    const user = userEvent.setup();
    const backend = testBackend({ signedIn: true });
    await openGarden(backend);
    backend.debug.touchRevision(backend.debug.seedIds.garden);
    await user.click(screen.getByRole('button', { name: /Version 2/ }));
    await user.click(screen.getByRole('button', { name: 'Restore version 1' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Restore' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/changed in another tab/);
  });

  it('explains when an old version cannot be restored because it is invalid', async () => {
    const user = userEvent.setup();
    const backend = testBackend({ signedIn: true });
    const { garden } = backend.debug.seedIds;
    const cur = await backend.getManifest(garden);
    const bad = backend.debug.addParseVersion(garden, {
      ...cur.manifest,
      blocks: [{ id: 'bad id', type: 'p', content: 'x', bbox: { x0: 0, y0: 0, x1: 0, y1: 0 } }],
    });
    const good = await backend.restoreVersion(garden, cur.version, (await backend.getManifest(garden)).revision);
    await openGarden(backend);
    await user.click(screen.getByRole('button', { name: new RegExp(`Version ${good.version}`) }));
    await user.click(screen.getByRole('button', { name: `Restore version ${bad}` }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Restore' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(new RegExp(`Version ${bad} can’t be restored`));
    expect(screen.getByRole('button', { name: new RegExp(`Version ${good.version}`) })).toBeInTheDocument();
  });

  it('updates book details and SEO', async () => {
    const user = userEvent.setup();
    const backend = testBackend({ signedIn: true });
    await openGarden(backend);
    const settings = screen.getByRole('complementary', { name: 'Book settings' });
    const author = within(settings).getByLabelText('Author');
    await user.clear(author);
    await user.type(author, 'M. Ellison');
    await user.click(within(settings).getByRole('button', { name: 'Update book details' }));
    expect(await within(settings).findByText('Book details updated.')).toBeInTheDocument();
    expect((await backend.getBook(backend.debug.seedIds.garden)).author).toBe('M. Ellison');

    await user.click(within(settings).getByRole('tab', { name: 'SEO' }));
    await user.type(within(settings).getByLabelText('Keywords'), ', shade , herbs,shade');
    await user.click(within(settings).getByRole('button', { name: 'Update SEO' }));
    await within(settings).findByText('SEO settings updated.');
    expect((await backend.getBook(backend.debug.seedIds.garden)).seoTags).toEqual(['gardening', 'balcony', 'shade', 'herbs']);
  });

  it('requires a title', async () => {
    const user = userEvent.setup();
    await openGarden();
    const settings = screen.getByRole('complementary', { name: 'Book settings' });
    await user.clear(within(settings).getByLabelText('Title'));
    await user.click(within(settings).getByRole('button', { name: 'Update book details' }));
    expect(within(settings).getByText('Enter a title.')).toBeInTheDocument();
  });

  it('supports keyboard navigation between settings tabs', async () => {
    const user = userEvent.setup();
    await openGarden();
    const settings = screen.getByRole('complementary', { name: 'Book settings' });
    within(settings).getByRole('tab', { name: 'Details' }).focus();
    await user.keyboard('{ArrowRight}');
    expect(within(settings).getByRole('tab', { name: 'SEO' })).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{End}');
    expect(within(settings).getByRole('tab', { name: 'AI enhancer' })).toHaveFocus();
  });

  it('keeps the AI enhancer off by default and asks for consent per book', async () => {
    const user = userEvent.setup();
    const backend = testBackend({ signedIn: true });
    await openGarden(backend);
    const settings = screen.getByRole('complementary', { name: 'Book settings' });
    await user.click(within(settings).getByRole('tab', { name: 'AI enhancer' }));
    const sw = within(settings).getByRole('switch', { name: 'Use the AI enhancer for this book' });
    expect(sw).toHaveAttribute('aria-checked', 'false');
    expect(within(settings).getByText(/Google Gemini/)).toBeInTheDocument();
    await user.click(sw);
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'));
    expect((await backend.getBook(backend.debug.seedIds.garden)).enhancerConsent).toBe(true);
    expect((await backend.getBook(backend.debug.seedIds.bread)).enhancerConsent).toBe(false);
  });

  // Typing into contenteditable in jsdom is slow on loaded machines.
  describe('unsaved changes', { timeout: 30_000 }, () => {
    const p1 = () => document.querySelector('[data-editable-for="g-ch1-p1"]') as HTMLElement;

    /** Types at the end of a paragraph; the 1.5 s autosave has not fired yet. */
    async function typeInBook(user: ReturnType<typeof userEvent.setup>, text: string) {
      const el = p1();
      act(() => el.focus());
      setSelectionOffsets(el, el.textContent!.length, el.textContent!.length);
      await user.keyboard(text);
      expect(screen.getByTestId('save-state')).toHaveTextContent('Unsaved changes');
    }

    async function chooseRestore(user: ReturnType<typeof userEvent.setup>) {
      await user.click(screen.getByRole('button', { name: /^Version \d/ }));
      await user.click(screen.getByRole('button', { name: 'Restore version 1' }));
      await user.click(within(screen.getByRole('dialog', { name: 'Restore version 1?' })).getByRole('button', { name: 'Restore' }));
    }

    it('saves keystrokes typed just before a restore, then restores', async () => {
      const user = userEvent.setup();
      const backend = testBackend({ signedIn: true });
      const bookId = backend.debug.seedIds.garden;
      await openGarden(backend);
      await typeInBook(user, ' Typed late.');
      await chooseRestore(user);
      // The edit went in as version 3 first, so restoring made version 4.
      expect(await screen.findByText('Version 1 was restored as version 4.', {}, { timeout: 10_000 })).toBeInTheDocument();
      const versions = await backend.listVersions(bookId);
      expect(versions.map((v) => [v.version, v.source])).toEqual([[4, 'revert'], [3, 'edit'], [2, 'edit'], [1, 'parse']]);
      const kept = (await backend.getManifest(bookId, 3)).manifest.blocks?.find((b) => b.id === 'g-ch1-p1');
      expect(kept?.content).toMatch(/Typed late\.$/);
    });

    it('asks before discarding changes that cannot be saved, and keeps them on cancel', async () => {
      const user = userEvent.setup();
      const backend = testBackend({ signedIn: true });
      const bookId = backend.debug.seedIds.garden;
      await openGarden(backend);
      await typeInBook(user, ' Mine.');
      backend.debug.touchRevision(bookId); // another tab saved: this save will conflict
      await chooseRestore(user);
      const prompt = await screen.findByRole('dialog', { name: 'Your latest changes are not saved' }, { timeout: 10_000 });
      await user.click(within(prompt).getByRole('button', { name: 'Cancel' }));
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      expect(p1().textContent).toMatch(/Mine\.$/);
      expect((await backend.listVersions(bookId)).some((v) => v.source === 'revert')).toBe(false);
    });

    it('restores after the user agrees to discard unsaved changes', async () => {
      const user = userEvent.setup();
      const backend = testBackend({ signedIn: true });
      const bookId = backend.debug.seedIds.garden;
      await openGarden(backend);
      await typeInBook(user, ' Mine.');
      backend.debug.failNext('not_authenticated'); // the save fails for good
      await chooseRestore(user);
      const prompt = await screen.findByRole('dialog', { name: 'Your latest changes are not saved' }, { timeout: 10_000 });
      await user.click(within(prompt).getByRole('button', { name: 'Discard them and restore' }));
      expect(await screen.findByText('Version 1 was restored as version 3.', {}, { timeout: 10_000 })).toBeInTheDocument();
      expect(p1().textContent).not.toMatch(/Mine\.$/);
      expect((await backend.listVersions(bookId)).map((v) => v.source)).toEqual(['revert', 'edit', 'parse']);
    });

    it('saves pending changes before going back to the library', async () => {
      const user = userEvent.setup();
      const backend = testBackend({ signedIn: true });
      const bookId = backend.debug.seedIds.garden;
      await openGarden(backend);
      await typeInBook(user, ' Before leaving.');
      await user.click(screen.getByRole('link', { name: 'Back to your books' }));
      expect(await screen.findByRole('heading', { name: 'Your books' }, { timeout: 10_000 })).toBeInTheDocument();
      const block = (await backend.getManifest(bookId)).manifest.blocks?.find((b) => b.id === 'g-ch1-p1');
      expect(block?.content).toMatch(/Before leaving\.$/);
    });

    it('asks before leaving when changes cannot be saved', async () => {
      const user = userEvent.setup();
      const backend = testBackend({ signedIn: true });
      await openGarden(backend);
      await typeInBook(user, ' Mine.');
      backend.debug.touchRevision(backend.debug.seedIds.garden);
      await user.click(screen.getByRole('link', { name: 'Codex' }));
      const prompt = await screen.findByRole('dialog', { name: 'Your latest changes are not saved' }, { timeout: 10_000 });
      await user.click(within(prompt).getByRole('button', { name: 'Cancel' }));
      expect(screen.queryByRole('heading', { name: 'Your books' })).not.toBeInTheDocument();
      await user.click(screen.getByRole('button', { name: 'Sign out' }));
      await user.click(within(await screen.findByRole('dialog', {}, { timeout: 10_000 })).getByRole('button', { name: 'Discard them and leave' }));
      expect(await screen.findByRole('heading', { name: /sign in/i }, { timeout: 10_000 })).toBeInTheDocument();
    });

    /** Library, then the book: browser back returns to the library. */
    async function openGardenFromLibrary(backend: ReturnType<typeof testBackend>) {
      const utils = renderApp(['/', `/books/${backend.debug.seedIds.garden}`], backend);
      await screen.findByRole('button', { name: /^Version \d/ });
      return utils;
    }

    it('browser back with nothing unsaved leaves at once', async () => {
      const backend = testBackend({ signedIn: true });
      const { router } = await openGardenFromLibrary(backend);
      await act(() => router.navigate(-1));
      expect(await screen.findByRole('heading', { name: 'Your books' })).toBeInTheDocument();
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('browser back waits for the pending save, then leaves', async () => {
      const user = userEvent.setup();
      const backend = testBackend({ signedIn: true });
      const bookId = backend.debug.seedIds.garden;
      const { router } = await openGardenFromLibrary(backend);
      // Where the app was when each save finished: still on the book.
      const pathAtSave: string[] = [];
      const save = backend.saveManifest.bind(backend);
      backend.saveManifest = async (...args) => {
        const r = await save(...args);
        pathAtSave.push(router.state.location.pathname);
        return r;
      };
      await typeInBook(user, ' Before back.');
      await act(() => router.navigate(-1));
      expect(await screen.findByRole('heading', { name: 'Your books' }, { timeout: 10_000 })).toBeInTheDocument();
      expect(router.state.location.pathname).toBe('/');
      const block = (await backend.getManifest(bookId)).manifest.blocks?.find((b) => b.id === 'g-ch1-p1');
      expect(block?.content).toMatch(/Before back\.$/);
      expect(pathAtSave).toEqual([`/books/${bookId}`]);
    });

    it('browser back asks when changes cannot be saved: Cancel stays, Discard leaves', async () => {
      const user = userEvent.setup();
      const backend = testBackend({ signedIn: true });
      const bookId = backend.debug.seedIds.garden;
      const { router } = await openGardenFromLibrary(backend);
      await typeInBook(user, ' Mine.');
      backend.debug.touchRevision(bookId); // another tab saved: this save will conflict
      await act(() => router.navigate(-1));
      let prompt = await screen.findByRole('dialog', { name: 'Your latest changes are not saved' }, { timeout: 10_000 });
      await user.click(within(prompt).getByRole('button', { name: 'Cancel' }));
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
      expect(router.state.location.pathname).toBe(`/books/${bookId}`);
      expect(p1().textContent).toMatch(/Mine\.$/);

      await act(() => router.navigate(-1));
      prompt = await screen.findByRole('dialog', { name: 'Your latest changes are not saved' }, { timeout: 10_000 });
      await user.click(within(prompt).getByRole('button', { name: 'Discard them and leave' }));
      expect(await screen.findByRole('heading', { name: 'Your books' }, { timeout: 10_000 })).toBeInTheDocument();
      expect(router.state.location.pathname).toBe('/');
    });

    it('warns before the page unloads while changes are unsaved', async () => {
      const user = userEvent.setup();
      await openGarden();
      const clean = new Event('beforeunload', { cancelable: true });
      window.dispatchEvent(clean);
      expect(clean.defaultPrevented).toBe(false);
      await typeInBook(user, ' x');
      const dirty = new Event('beforeunload', { cancelable: true });
      window.dispatchEvent(dirty);
      expect(dirty.defaultPrevented).toBe(true);
    });
  });
});
