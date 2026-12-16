import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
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
});
