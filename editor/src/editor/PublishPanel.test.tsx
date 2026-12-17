import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderApp, testBackend } from '../test/render';

async function openGarden(backend = testBackend({ signedIn: true })) {
  const utils = renderApp(`/books/${backend.debug.seedIds.garden}`, backend);
  await screen.findByRole('button', { name: /^Version \d/ });
  const panel = screen.getByRole('region', { name: 'Publishing' });
  return { ...utils, panel };
}

afterEach(() => {
  vi.unstubAllEnvs();
});

describe('publishing panel', () => {
  it('starts unpublished and says published books are hidden from search engines', async () => {
    const { panel } = await openGarden();
    expect(within(panel).getByText('Not published.')).toBeInTheDocument();
    expect(within(panel).getByText('Published books are hidden from search engines for now.')).toBeInTheDocument();
    expect(within(panel).getByRole('button', { name: 'Publish' })).toBeInTheDocument();
    expect(within(panel).queryByRole('button', { name: 'Unpublish' })).not.toBeInTheDocument();
  });

  it('requires the rights checkbox, publishes, and asks again next time', async () => {
    vi.stubEnv('VITE_READER_URL', 'https://read.example.org/');
    const user = userEvent.setup();
    const { panel, backend } = await openGarden();
    const rights = within(panel).getByRole('checkbox', { name: 'I have the rights to publish this book' });

    await user.click(within(panel).getByRole('button', { name: 'Publish' }));
    expect(within(panel).getByText('Confirm that you have the rights to publish this book.')).toBeInTheDocument();
    expect(rights).toHaveFocus();
    expect(rights).toHaveAttribute('aria-invalid', 'true');
    expect((await backend.getBook(backend.debug.seedIds.garden)).isPublished).toBe(false);

    await user.click(rights);
    await user.click(within(panel).getByRole('button', { name: 'Publish' }));
    expect(await within(panel).findByText('The book is published. Anyone with the link can read it.')).toBeInTheDocument();
    expect(within(panel).getByText(/^Published on /)).toBeInTheDocument();
    const slug = (await backend.getBook(backend.debug.seedIds.garden)).slug;
    expect(within(panel).getByRole('link', { name: `https://read.example.org/b/${slug}` })).toHaveAttribute('target', '_blank');
    expect(within(panel).getByRole('button', { name: 'Update published book' })).toBeInTheDocument();
    // The confirmation is for one publish only.
    expect(rights).not.toBeChecked();
    expect(within(panel).queryByText('Changes not yet published.', { exact: false })).not.toBeInTheDocument();
  });

  it('copies the full link', async () => {
    vi.stubEnv('VITE_READER_URL', 'https://read.example.org');
    const user = userEvent.setup();
    const backend = testBackend({ signedIn: true });
    const { panel } = await openGarden(backend);
    await user.click(within(panel).getByRole('checkbox'));
    await user.click(within(panel).getByRole('button', { name: 'Publish' }));
    await within(panel).findByRole('button', { name: 'Copy link' });
    const write = vi.spyOn(navigator.clipboard, 'writeText');
    await user.click(within(panel).getByRole('button', { name: 'Copy link' }));
    const slug = (await backend.getBook(backend.debug.seedIds.garden)).slug;
    expect(write).toHaveBeenCalledWith(`https://read.example.org/b/${slug}`);
    expect(await within(panel).findByText('Link copied.')).toBeInTheDocument();
  });

  it('shows the path and a hint when the reader address is not set', async () => {
    vi.stubEnv('VITE_READER_URL', '');
    const user = userEvent.setup();
    const { panel, backend } = await openGarden();
    await user.click(within(panel).getByRole('checkbox'));
    await user.click(within(panel).getByRole('button', { name: 'Publish' }));
    const slug = (await backend.getBook(backend.debug.seedIds.garden)).slug;
    expect(await within(panel).findByText(`/b/${slug}`)).toBeInTheDocument();
    expect(within(panel).getByText(/VITE_READER_URL/)).toBeInTheDocument();
    expect(within(panel).getByRole('button', { name: 'Copy address' })).toBeInTheDocument();
  });

  it('shows "Changes not yet published" after a settings change, and clears it on update', async () => {
    const user = userEvent.setup();
    const { panel } = await openGarden();
    await user.click(within(panel).getByRole('checkbox'));
    await user.click(within(panel).getByRole('button', { name: 'Publish' }));
    await within(panel).findByRole('button', { name: 'Update published book' });

    const settings = screen.getByRole('complementary', { name: 'Book settings' });
    const author = within(settings).getByLabelText('Author');
    await user.clear(author);
    await user.type(author, 'Someone Else');
    await user.click(within(settings).getByRole('button', { name: 'Update book details' }));
    expect(await within(panel).findByText('Changes not yet published.', { exact: false })).toBeInTheDocument();

    await user.click(within(panel).getByRole('checkbox'));
    await user.click(within(panel).getByRole('button', { name: 'Update published book' }));
    expect(await within(panel).findByText('The published book was updated.')).toBeInTheDocument();
    expect(within(panel).queryByText('Changes not yet published.', { exact: false })).not.toBeInTheDocument();
  });

  it('unpublishes after confirmation, and Cancel keeps it published', async () => {
    const user = userEvent.setup();
    const { panel, backend } = await openGarden();
    await user.click(within(panel).getByRole('checkbox'));
    await user.click(within(panel).getByRole('button', { name: 'Publish' }));
    await user.click(await within(panel).findByRole('button', { name: 'Unpublish' }));

    let dialog = screen.getByRole('dialog', { name: /^Unpublish “A Field Guide to Quiet Gardens”\?$/ });
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect((await backend.getBook(backend.debug.seedIds.garden)).isPublished).toBe(true);

    await user.click(within(panel).getByRole('button', { name: 'Unpublish' }));
    dialog = screen.getByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Unpublish' }));
    expect(await within(panel).findByText('The book is no longer published. Its link stops working.')).toBeInTheDocument();
    expect(within(panel).getByText('Not published.')).toBeInTheDocument();
    expect(within(panel).getByRole('heading', { name: 'Publishing' })).toHaveFocus();
    expect(backend.debug.publicFiles()).toEqual([]);
  });

  it('explains the rate limit', async () => {
    const user = userEvent.setup();
    const { panel, backend } = await openGarden();
    await user.click(within(panel).getByRole('checkbox'));
    backend.debug.failNext('rate_limited');
    await user.click(within(panel).getByRole('button', { name: 'Publish' }));
    expect(await within(panel).findByRole('alert')).toHaveTextContent('too often in the last hour');
    await waitFor(() => expect(within(panel).getByRole('button', { name: 'Publish' })).toBeEnabled());
  });
});
