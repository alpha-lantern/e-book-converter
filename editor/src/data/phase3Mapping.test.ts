import { coverPathOf, coverSourceOf, customCoverPaths } from './supabase';
import { fromFunctionError, fromPostgrestError } from './supabaseErrors';

const OWNER = '11111111-1111-4111-8111-111111111111';
const BOOK = '22222222-2222-4222-8222-222222222222';
const COVER = '33333333-3333-4333-8333-333333333333';

function httpError(status: number, body: unknown) {
  return { name: 'FunctionsHttpError', context: new Response(typeof body === 'string' ? body : JSON.stringify(body), { status }) };
}

describe('phase 3 error mapping (supabase)', () => {
  it('maps the slug guard and set_custom_cover codes', () => {
    expect(fromPostgrestError({ code: 'P0001', message: 'not_allowed', details: 'Unpublish the book before changing its address.' })).toMatchObject({
      code: 'not_allowed',
      detail: 'Unpublish the book before changing its address.',
    });
    expect(fromPostgrestError({ code: 'P0001', message: 'slug_taken' }).code).toBe('slug_taken');
    expect(fromPostgrestError({ code: 'P0001', message: 'invalid_file' }).code).toBe('invalid_file');
    expect(fromPostgrestError({ code: 'P0001', message: 'invalid_slug', details: 'Use lowercase letters' })).toMatchObject({
      code: 'unknown',
      message: 'invalid_slug',
      detail: 'Use lowercase letters',
    });
  });

  it('maps a unique-index race on books_slug_key to slug_taken, and other 23505s to unknown', () => {
    expect(fromPostgrestError({ code: '23505', message: 'duplicate key value violates unique constraint "books_slug_key"' }).code).toBe('slug_taken');
    expect(fromPostgrestError({ code: '23505', message: 'duplicate key value violates unique constraint "other_key"' }).code).toBe('unknown');
  });

  it('reads the publish-book error body', async () => {
    expect(await fromFunctionError(httpError(400, { error: 'not_allowed', message: 'Confirm the rights.' }), 'x')).toMatchObject({
      code: 'not_allowed',
      detail: 'Confirm the rights.',
    });
    expect((await fromFunctionError(httpError(429, { error: 'rate_limited', message: 'Too many.' }), 'x')).code).toBe('rate_limited');
    expect((await fromFunctionError(httpError(422, { error: 'invalid_manifest', message: 'Block 3: …' }), 'x')).detail).toBe('Block 3: …');
    expect((await fromFunctionError(httpError(409, { error: 'version_conflict', message: 'Changed.' }), 'x')).code).toBe('version_conflict');
    const unknown = await fromFunctionError(httpError(500, { error: 'unknown', message: 'Could not copy the book’s images. Try again.' }), 'Publishing failed.');
    expect(unknown).toMatchObject({ code: 'unknown', message: 'Publishing failed.', detail: 'Could not copy the book’s images. Try again.' });
  });

  it('falls back to the status when the body is not JSON', async () => {
    expect((await fromFunctionError(httpError(401, 'Invalid JWT'), 'x')).code).toBe('not_authenticated');
    expect((await fromFunctionError(httpError(502, '<html>'), 'Publishing failed.'))).toMatchObject({ code: 'unknown', message: 'Publishing failed.' });
    expect((await fromFunctionError({ name: 'FunctionsFetchError', message: 'Failed to send a request' }, 'x')).code).toBe('network');
  });
});

describe('cover paths (supabase)', () => {
  it('prefers the custom cover, then the parsed one', () => {
    const row = { id: BOOK, owner_id: OWNER, custom_cover_id: COVER, parsed_cover_prefix: 'p3' };
    expect(coverPathOf(row)).toBe(`${OWNER}/${BOOK}/covers/${COVER}.webp`);
    expect(coverSourceOf(row)).toBe('custom');
    expect(coverPathOf({ ...row, custom_cover_id: null })).toBe(`${OWNER}/${BOOK}/p3/cover.webp`);
    expect(coverSourceOf({ ...row, custom_cover_id: null })).toBe('parsed');
    expect(coverPathOf({ ...row, custom_cover_id: null, parsed_cover_prefix: null })).toBeNull();
    expect(coverSourceOf({ custom_cover_id: null, parsed_cover_prefix: null })).toBe('none');
  });

  it('never builds a path from malformed parts', () => {
    const row = { id: BOOK, owner_id: OWNER, custom_cover_id: null, parsed_cover_prefix: '../p1' };
    expect(coverPathOf(row)).toBeNull();
    expect(coverPathOf({ ...row, custom_cover_id: '../../x' })).toBeNull();
    expect(coverPathOf({ ...row, parsed_cover_prefix: 'p1', owner_id: 'someone/else' })).toBeNull();
    expect(coverPathOf({ ...row, parsed_cover_prefix: 'p1', owner_id: undefined })).toBeNull();
  });

  it('names the three custom cover files as the storage policy expects', () => {
    expect(customCoverPaths(OWNER, BOOK, COVER)).toEqual([
      `${OWNER}/${BOOK}/covers/${COVER}.webp`,
      `${OWNER}/${BOOK}/covers/${COVER}-192.png`,
      `${OWNER}/${BOOK}/covers/${COVER}-512.png`,
    ]);
  });
});
