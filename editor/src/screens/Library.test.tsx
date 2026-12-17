import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { pdfFile, renderApp, testBackend } from '../test/render';

function card(title: RegExp | string) {
  return screen.getAllByRole('listitem').find((li) => within(li).queryByRole('heading', { name: title }))!;
}

describe('library', () => {
  it('lists books with status, progress text and friendly failures', async () => {
    renderApp('/');
    expect(await screen.findByRole('heading', { name: 'A Field Guide to Quiet Gardens' })).toBeInTheDocument();
    const garden = card('A Field Guide to Quiet Gardens');
    expect(within(garden).getByText('Ready')).toBeInTheDocument();
    expect(within(garden).getByRole('link', { name: 'Open' })).toHaveAttribute('href', expect.stringMatching(/^\/books\//));

    const scanned = card('Scanned Parish Newsletter');
    expect(within(scanned).getByText('Failed')).toBeInTheDocument();
    expect(within(scanned).getByText(/no text could be recognised/)).toBeInTheDocument();
    expect(within(scanned).queryByText(/ocr_no_text/)).not.toBeInTheDocument();

    const processing = card('Harbour Lights (draft)');
    expect(within(processing).getByText('Converting')).toBeInTheDocument();
    expect(within(processing).getByText('Queued')).toBeInTheDocument();
    expect(within(processing).queryByRole('link', { name: 'Open' })).not.toBeInTheDocument();
  });

  it('updates status live and announces when a book is ready', async () => {
    renderApp('/', testBackend({ signedIn: true, autoProcessSeed: true, parseStepMs: 10 }));
    await screen.findByRole('heading', { name: 'Harbour Lights (draft)' });
    await waitFor(() => expect(within(card('Harbour Lights (draft)')).getByText('Ready')).toBeInTheDocument(), { timeout: 3000 });
    expect(screen.getByText('“Harbour Lights (draft)” is ready.')).toBeInTheDocument();
  });

  it('deletes a book after confirmation, and Cancel keeps it', async () => {
    const user = userEvent.setup();
    renderApp('/');
    await screen.findByRole('heading', { name: 'Weeknight Bread Notes' });
    await user.click(within(card('Weeknight Bread Notes')).getByRole('button', { name: 'Delete' }));
    let dialog = screen.getByRole('dialog', { name: 'Delete “Weeknight Bread Notes”?' });
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Weeknight Bread Notes' })).toBeInTheDocument();

    await user.click(within(card('Weeknight Bread Notes')).getByRole('button', { name: 'Delete' }));
    dialog = screen.getByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Delete book' }));
    await waitFor(() => expect(screen.queryByRole('heading', { name: 'Weeknight Bread Notes' })).not.toBeInTheDocument());
    expect(screen.getByText('“Weeknight Bread Notes” was deleted.')).toBeInTheDocument();
  });

  it('keeps the book and shows a retryable error when its files cannot be removed', async () => {
    const user = userEvent.setup();
    const { backend } = renderApp('/');
    await screen.findByRole('heading', { name: 'Weeknight Bread Notes' });
    backend.debug.failFileRemoval();
    await user.click(within(card('Weeknight Bread Notes')).getByRole('button', { name: 'Delete' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete book' }));
    expect(await screen.findByText(/could not remove all of this book’s files, so the book was kept/, {}, { timeout: 10_000 })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Weeknight Bread Notes' })).toBeInTheDocument();
    // Retrying works.
    await user.click(within(card('Weeknight Bread Notes')).getByRole('button', { name: 'Delete' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete book' }));
    await waitFor(() => expect(screen.queryByRole('heading', { name: 'Weeknight Bread Notes' })).not.toBeInTheDocument());
  });

  it('explains that converting again makes a new version without merging edits', async () => {
    const user = userEvent.setup();
    renderApp('/');
    await screen.findByRole('heading', { name: 'A Field Guide to Quiet Gardens' });
    await user.click(within(card('A Field Guide to Quiet Gardens')).getByRole('button', { name: 'Convert again' }));
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveTextContent(/new version/);
    expect(dialog).toHaveTextContent(/not merged/);
    await user.click(within(dialog).getByRole('button', { name: 'Convert again' }));
    await waitFor(() => expect(within(card('A Field Guide to Quiet Gardens')).getByText('Converting')).toBeInTheDocument());

    // A second request straight away hits the cooldown once the first parse finishes.
    await waitFor(() => expect(within(card('A Field Guide to Quiet Gardens')).getByText('Ready')).toBeInTheDocument(), { timeout: 3000 });
    await user.click(within(card('A Field Guide to Quiet Gardens')).getByRole('button', { name: 'Convert again' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Convert again' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/converted very recently/);
  });

  it('shows an empty state', async () => {
    renderApp('/', testBackend({ seed: false, signedIn: true }));
    expect(await screen.findByText('No books yet.')).toBeInTheDocument();
  });
});

describe('upload', () => {
  async function openUpload() {
    const user = userEvent.setup({ applyAccept: false });
    renderApp('/');
    await screen.findByRole('heading', { name: 'Your books' });
    await user.click(screen.getByRole('button', { name: 'Upload PDF' }));
    return user;
  }

  it('uploads a PDF, shows progress, and adds it to the library', async () => {
    const user = await openUpload();
    await user.upload(screen.getByLabelText(/choose a pdf/i), pdfFile('Lighthouse Keepers.pdf'));
    expect(await screen.findByText(/is uploaded and converting/)).toBeInTheDocument();
    expect(screen.getByRole('progressbar', { name: 'Upload progress' })).toHaveAttribute('value', '100');
    expect(await screen.findByRole('heading', { name: 'Lighthouse Keepers' })).toBeInTheDocument();
  });

  it('rejects files that are not PDFs', async () => {
    const user = await openUpload();
    await user.upload(screen.getByLabelText(/choose a pdf/i), new File(['hi'], 'notes.docx', { type: 'application/msword' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/Only PDF files/);
  });

  it('rejects PDFs over 50 MB before uploading', async () => {
    const user = await openUpload();
    await user.upload(screen.getByLabelText(/choose a pdf/i), pdfFile('huge.pdf', 60 * 1024 * 1024));
    expect(await screen.findByRole('alert')).toHaveTextContent(/larger than 50 MB/);
  });

  it('rejects renamed files without the PDF signature', async () => {
    const user = await openUpload();
    await user.upload(screen.getByLabelText(/choose a pdf/i), new File(['PK zip data'], 'fake.pdf', { type: 'application/pdf' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/Only PDF files/);
  });

  it('accepts a dropped file', async () => {
    await openUpload();
    const { fireEvent } = await import('@testing-library/react');
    fireEvent.drop(screen.getByTestId('dropzone'), { dataTransfer: { files: [pdfFile('Dropped Notes.pdf')] } });
    expect(await screen.findByRole('heading', { name: 'Dropped Notes' })).toBeInTheDocument();
  });

  it('shows each book’s cover, or a neutral placeholder', async () => {
    const backend = testBackend({ signedIn: true });
    await backend.publish(backend.debug.seedIds.garden, { confirmRights: true });
    renderApp('/', backend);
    await screen.findByRole('heading', { name: 'A Field Guide to Quiet Gardens' });
    const garden = card('A Field Guide to Quiet Gardens');
    const cover = within(garden).getByTestId('book-cover');
    expect(cover).toHaveAttribute('src', (await backend.getBook(backend.debug.seedIds.garden)).coverUrl);
    // Decorative: the card's heading already names the book.
    expect(cover).toHaveAttribute('alt', '');
    expect(within(garden).getByText(/Published/)).toBeInTheDocument();

    const bread = card('Weeknight Bread Notes');
    expect(within(bread).queryByTestId('book-cover')).not.toBeInTheDocument();
    expect(within(bread).getByTestId('book-cover-placeholder')).toHaveAttribute('aria-hidden', 'true');
  });

  it('falls back to the placeholder when a cover cannot be loaded', async () => {
    renderApp('/');
    await screen.findByRole('heading', { name: 'A Field Guide to Quiet Gardens' });
    const garden = card('A Field Guide to Quiet Gardens');
    fireEvent.error(within(garden).getByTestId('book-cover'));
    expect(within(garden).getByTestId('book-cover-placeholder')).toBeInTheDocument();
  });
});
