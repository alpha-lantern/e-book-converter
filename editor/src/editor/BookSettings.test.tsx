import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { BackendError } from '../data/backend';
import { prepareCoverFiles } from '../data/coverFiles';
import { renderApp, testBackend } from '../test/render';

vi.mock('../data/coverFiles', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../data/coverFiles')>();
  return { ...actual, prepareCoverFiles: vi.fn() };
});

const prepared = () => ({
  image: new Blob(['w'], { type: 'image/webp' }),
  icon192: new Blob(['p'], { type: 'image/png' }),
  icon512: new Blob(['p'], { type: 'image/png' }),
});

async function openBook(which: 'garden' | 'bread' = 'garden', backend = testBackend({ signedIn: true })) {
  renderApp(`/books/${backend.debug.seedIds[which]}`, backend);
  await screen.findByRole('button', { name: /^Version \d/ });
  const settings = screen.getByRole('complementary', { name: 'Book settings' });
  return { backend, settings };
}

describe('book settings: web address', () => {
  it('changes the address while unpublished', async () => {
    const user = userEvent.setup();
    const { backend, settings } = await openBook();
    const field = within(settings).getByLabelText('Web address');
    await user.clear(field);
    await user.type(field, 'quiet-gardens');
    await user.click(within(settings).getByRole('button', { name: 'Update address' }));
    expect(await within(settings).findByText('Web address updated.')).toBeInTheDocument();
    expect((await backend.getBook(backend.debug.seedIds.garden)).slug).toBe('quiet-gardens');
    expect(within(settings).getByText('/b/quiet-gardens')).toBeInTheDocument();
  });

  it('shows format errors inline without calling the server', async () => {
    const user = userEvent.setup();
    const { backend, settings } = await openBook();
    const spy = vi.spyOn(backend, 'updateBook');
    const field = within(settings).getByLabelText('Web address');
    await user.clear(field);
    await user.type(field, 'Quiet Gardens!');
    await user.click(within(settings).getByRole('button', { name: 'Update address' }));
    expect(within(settings).getByText(/lowercase letters, digits and single hyphens \(at most 200/)).toBeInTheDocument();
    expect(field).toHaveAttribute('aria-invalid', 'true');
    expect(field).toHaveAccessibleDescription(expect.stringMatching(/lowercase letters/));
    expect(spy).not.toHaveBeenCalled();
  });

  it('shows a taken address inline', async () => {
    const user = userEvent.setup();
    const { backend, settings } = await openBook();
    const other = await backend.getBook(backend.debug.seedIds.bread);
    const field = within(settings).getByLabelText('Web address');
    await user.clear(field);
    await user.click(field);
    await user.paste(other.slug);
    await user.click(within(settings).getByRole('button', { name: 'Update address' }));
    expect(
      await within(settings).findByText('Another book already uses this address. Choose another one.', {}, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(field).toHaveAttribute('aria-invalid', 'true');
  });

  it('is read-only with a note while published', async () => {
    const backend = testBackend({ signedIn: true });
    await backend.publish(backend.debug.seedIds.garden, { confirmRights: true });
    const { settings } = await openBook('garden', backend);
    const field = within(settings).getByLabelText('Web address');
    expect(field).toHaveAttribute('readonly');
    expect(within(settings).getByText(/Unpublish it to change the address/)).toBeInTheDocument();
    expect(within(settings).queryByRole('button', { name: 'Update address' })).not.toBeInTheDocument();
  });
});

describe('book settings: cover', () => {
  beforeEach(() => {
    vi.mocked(prepareCoverFiles).mockReset();
  });

  it('shows the parsed first page and uploads a custom cover', async () => {
    const user = userEvent.setup();
    vi.mocked(prepareCoverFiles).mockResolvedValue(prepared());
    const { backend, settings } = await openBook();
    await user.click(within(settings).getByRole('tab', { name: 'Cover' }));
    expect(within(settings).getByRole('img', { name: 'Cover of A Field Guide to Quiet Gardens' })).toBeInTheDocument();
    expect(within(settings).getByText('The first page of the PDF.')).toBeInTheDocument();
    expect(within(settings).queryByRole('button', { name: 'Use first page' })).not.toBeInTheDocument();

    const file = new File(['img'], 'cover.png', { type: 'image/png' });
    await user.upload(within(settings).getByLabelText('Cover image file'), file);
    expect(await within(settings).findByText('Cover updated.')).toBeInTheDocument();
    expect(prepareCoverFiles).toHaveBeenCalledWith(file);
    expect(within(settings).getByText('Your uploaded cover.')).toBeInTheDocument();
    expect((await backend.getBook(backend.debug.seedIds.garden)).coverSource).toBe('custom');

    await user.click(within(settings).getByRole('button', { name: 'Use first page' }));
    expect(await within(settings).findByText('The first page of the PDF is the cover again.')).toBeInTheDocument();
    expect((await backend.getBook(backend.debug.seedIds.garden)).coverSource).toBe('parsed');
  });

  it('shows a placeholder when there is no cover, and explains a refused file', async () => {
    const user = userEvent.setup();
    vi.mocked(prepareCoverFiles).mockRejectedValue(new BackendError('invalid_file', 'too_large', 'This image is larger than 10 MB. Choose a smaller one.'));
    const { settings } = await openBook('bread');
    await user.click(within(settings).getByRole('tab', { name: 'Cover' }));
    expect(within(settings).getByRole('img', { name: 'No cover' })).toBeInTheDocument();
    await user.upload(within(settings).getByLabelText('Cover image file'), new File(['x'], 'big.jpg', { type: 'image/jpeg' }));
    expect(await within(settings).findByRole('alert')).toHaveTextContent('larger than 10 MB');
    expect(within(settings).getByRole('img', { name: 'No cover' })).toBeInTheDocument();
  });

  it('marks a published book as behind after a cover change', async () => {
    const user = userEvent.setup();
    vi.mocked(prepareCoverFiles).mockResolvedValue(prepared());
    const backend = testBackend({ signedIn: true });
    await backend.publish(backend.debug.seedIds.garden, { confirmRights: true });
    const { settings } = await openBook('garden', backend);
    const panel = screen.getByRole('region', { name: 'Publishing' });
    expect(within(panel).queryByText('Changes not yet published.', { exact: false })).not.toBeInTheDocument();
    await user.click(within(settings).getByRole('tab', { name: 'Cover' }));
    await user.upload(within(settings).getByLabelText('Cover image file'), new File(['img'], 'c.webp', { type: 'image/webp' }));
    await within(settings).findByText('Cover updated.');
    expect(within(panel).getByText('Changes not yet published.', { exact: false })).toBeInTheDocument();
  });
});
