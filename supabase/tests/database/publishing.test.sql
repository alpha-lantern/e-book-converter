-- pgTAP tests for supabase/migrations/20261219000000_publishing_and_covers.sql
-- (publications, record_publication / clear_publication / take_publish_slot,
-- set_custom_cover, get_published_book, published_books, slug rules,
-- record_parse_version p_has_cover + validation, the published bucket and
-- the anon negative cases of docs/phase-3/CONTRACTS.md section 3).
-- Run locally with: supabase test db
-- Everything runs in one transaction and is rolled back.

BEGIN;
CREATE EXTENSION IF NOT EXISTS pgtap WITH SCHEMA extensions;

SELECT plan(116);

-- ---------------------------------------------------------------------------
-- Fixtures (as postgres)
-- ---------------------------------------------------------------------------
-- User E: 55555555-..., user F: 66666666-...
INSERT INTO auth.users (id, email, aud, role)
VALUES ('55555555-5555-4555-8555-555555555555', 'e@example.test', 'authenticated', 'authenticated'),
       ('66666666-6666-4666-8666-666666666666', 'f@example.test', 'authenticated', 'authenticated');

INSERT INTO public.books (id, owner_id, title, slug, status)
VALUES ('eeeeeeee-0000-4000-8000-000000000001', '55555555-5555-4555-8555-555555555555', 'E one', 'pub-e-one', 'processing'),
       ('eeeeeeee-0000-4000-8000-000000000002', '55555555-5555-4555-8555-555555555555', 'E two', 'pub-e-two', 'processing'),
       ('ffffffff-0000-4000-8000-000000000001', '66666666-6666-4666-8666-666666666666', 'F one', 'pub-f-one', 'processing');

CREATE FUNCTION public._t_block(p_id text, p_type text DEFAULT 'p', p_content text DEFAULT 'text',
                                p_extra jsonb DEFAULT '{}'::jsonb)
RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
    SELECT jsonb_build_object('id', p_id, 'type', p_type, 'content', p_content,
                              'bbox', jsonb_build_object('x0', 0, 'y0', 0, 'x1', 0, 'y1', 0)) || p_extra
$$;
CREATE FUNCTION public._t_manifest(p_blocks jsonb)
RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
    SELECT jsonb_build_object('meta', jsonb_build_object('title', 'PDF title', 'author', 'Ann', 'base_size', 12),
                              'blocks', p_blocks)
$$;
-- A manifest with a visible image, a hidden paragraph and a hidden image.
CREATE FUNCTION public._t_book_manifest()
RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
    SELECT public._t_manifest(jsonb_build_array(
        public._t_block('p1', 'p', 'visible text'),
        public._t_block('i1', 'image', '', '{"src": "assets/img1.webp"}'),
        public._t_block('h1', 'p', 'secret draft', '{"properties": {"hidden": true}}'),
        public._t_block('i2', 'image', '', '{"src": "assets/img2.webp", "properties": {"hidden": true}}'),
        public._t_block('p2', 'p', 'shown', '{"properties": {"hidden": false}}')))
$$;
CREATE FUNCTION public._t_rev(p_book uuid)
RETURNS bigint LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT mv.revision FROM public.manifest_versions mv
      JOIN public.books b ON b.id = mv.book_id AND mv.version = b.current_version
     WHERE b.id = p_book
$$;
GRANT EXECUTE ON FUNCTION public._t_block(text, text, text, jsonb), public._t_manifest(jsonb),
                          public._t_book_manifest(), public._t_rev(uuid) TO anon, authenticated, service_role;

-- ---------------------------------------------------------------------------
-- Static checks
-- ---------------------------------------------------------------------------
SELECT has_table('public', 'publications', 'publications table exists');
SELECT has_column('public', 'books', 'parsed_cover_prefix', 'books.parsed_cover_prefix exists');
SELECT has_column('public', 'books', 'custom_cover_id', 'books.custom_cover_id exists');
SELECT has_column('public', 'books', 'current_publication', 'books.current_publication exists');
SELECT ok(EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'public.books'::regclass AND conname = 'books_current_publication_fkey'
                     AND confrelid = 'public.publications'::regclass AND confdeltype = 'n'),
          'books.current_publication references publications ON DELETE SET NULL');
SELECT ok(EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'public.publications'::regclass AND contype = 'f'
                     AND confrelid = 'public.books'::regclass AND confdeltype = 'c'),
          'publications.book_id references books ON DELETE CASCADE');
SELECT ok(EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'public.books'::regclass AND conname = 'books_slug_key' AND contype = 'u'),
          'the slug unique constraint is named books_slug_key (editor maps its 23505 to slug_taken)');
SELECT ok(NOT has_column_privilege('authenticated', 'public.books', 'is_published', 'UPDATE'),
          'authenticated cannot update books.is_published');
SELECT ok(has_column_privilege('authenticated', 'public.books', 'slug', 'UPDATE'),
          'authenticated can update books.slug (guarded)');
SELECT ok(NOT has_column_privilege('authenticated', 'public.books', 'custom_cover_id', 'UPDATE')
          AND NOT has_column_privilege('authenticated', 'public.books', 'parsed_cover_prefix', 'UPDATE')
          AND NOT has_column_privilege('authenticated', 'public.books', 'current_publication', 'UPDATE'),
          'authenticated cannot update the cover / publication columns');
SELECT ok(NOT has_function_privilege('anon', 'public.record_publication(uuid,uuid,uuid,integer,bigint,text)', 'EXECUTE')
          AND NOT has_function_privilege('authenticated', 'public.record_publication(uuid,uuid,uuid,integer,bigint,text)', 'EXECUTE')
          AND NOT has_function_privilege('anon', 'public.clear_publication(uuid,uuid)', 'EXECUTE')
          AND NOT has_function_privilege('authenticated', 'public.clear_publication(uuid,uuid)', 'EXECUTE')
          AND NOT has_function_privilege('anon', 'public.take_publish_slot(uuid)', 'EXECUTE')
          AND NOT has_function_privilege('authenticated', 'public.take_publish_slot(uuid)', 'EXECUTE'),
          'clients cannot execute record_publication / clear_publication / take_publish_slot');
SELECT ok(has_function_privilege('service_role', 'public.record_publication(uuid,uuid,uuid,integer,bigint,text)', 'EXECUTE')
          AND has_function_privilege('service_role', 'public.clear_publication(uuid,uuid)', 'EXECUTE')
          AND has_function_privilege('service_role', 'public.take_publish_slot(uuid)', 'EXECUTE'),
          'service_role can execute the publication RPCs');
SELECT ok(has_function_privilege('authenticated', 'public.set_custom_cover(uuid,uuid)', 'EXECUTE')
          AND NOT has_function_privilege('anon', 'public.set_custom_cover(uuid,uuid)', 'EXECUTE'),
          'set_custom_cover is for authenticated only');
SELECT ok(has_function_privilege('anon', 'public.get_published_book(text)', 'EXECUTE'),
          'anon can execute get_published_book');
SELECT ok(has_function_privilege('service_role', 'public.record_parse_version(uuid,integer,jsonb,text,boolean)', 'EXECUTE')
          AND NOT has_function_privilege('authenticated', 'public.record_parse_version(uuid,integer,jsonb,text,boolean)', 'EXECUTE')
          AND NOT has_function_privilege('anon', 'public.record_parse_version(uuid,integer,jsonb,text,boolean)', 'EXECUTE'),
          'record_parse_version (with p_has_cover) is service_role only');
SELECT is((SELECT count(*)::int FROM pg_proc
            WHERE proname = 'record_parse_version' AND pronamespace = 'public'::regnamespace),
          1, 'record_parse_version has a single overload (no ambiguous calls)');
SELECT ok(NOT has_function_privilege('anon', 'public.codex_strip_hidden(jsonb)', 'EXECUTE')
          AND NOT has_function_privilege('authenticated', 'public.codex_strip_hidden(jsonb)', 'EXECUTE')
          AND NOT has_function_privilege('anon', 'public.books_slug_in_use(text,uuid)', 'EXECUTE'),
          'helper functions are not exposed to anon');
SELECT results_eq($$ SELECT public, file_size_limit, allowed_mime_types FROM storage.buckets WHERE id = 'published' $$,
                  $$ VALUES (true, 10485760::bigint, ARRAY['image/webp', 'image/png', 'image/jpeg']) $$,
                  'published bucket is public, 10 MiB, webp/png/jpeg only');
SELECT is((SELECT count(*)::int FROM pg_policies
            WHERE schemaname = 'storage' AND tablename = 'objects'
              AND (COALESCE(qual, '') LIKE '%published%' OR COALESCE(with_check, '') LIKE '%published%')),
          0, 'no storage policy mentions the published bucket (service_role only)');
SELECT is((SELECT count(*)::int FROM pg_policies
            WHERE schemaname = 'public'
              AND policyname IN ('Public can view manifests for published books',
                                 'Public can view widgets for published books',
                                 'Public can view published books')),
          0, 'the public live-data policies are dropped');
SELECT ok(NOT has_table_privilege('anon', 'public.codex_manifests', 'SELECT')
          AND NOT has_table_privilege('anon', 'public.widgets', 'SELECT')
          AND NOT has_table_privilege('anon', 'public.publications', 'SELECT')
          AND NOT has_table_privilege('anon', 'public.books', 'SELECT'),
          'anon has no SELECT on codex_manifests, widgets, publications or books');
SELECT ok(NOT has_table_privilege('authenticated', 'public.publications', 'INSERT')
          AND NOT has_table_privilege('authenticated', 'public.publications', 'UPDATE')
          AND NOT has_table_privilege('authenticated', 'public.publications', 'DELETE'),
          'authenticated cannot write publications');
SELECT has_table('private', 'publish_rate', 'private.publish_rate exists');
SELECT ok(NOT has_table_privilege('service_role', 'private.publish_rate', 'SELECT,INSERT,UPDATE,DELETE')
          AND NOT has_table_privilege('authenticated', 'private.publish_rate', 'SELECT,INSERT,UPDATE,DELETE')
          AND NOT has_function_privilege('service_role', 'private.take_publish_slot(uuid)', 'EXECUTE'),
          'no API role reaches the publish counters directly');
SELECT is(public.codex_strip_hidden(public._t_book_manifest()) -> 'blocks',
          jsonb_build_array(public._t_block('p1', 'p', 'visible text'),
                            public._t_block('i1', 'image', '', '{"src": "assets/img1.webp"}'),
                            public._t_block('p2', 'p', 'shown', '{"properties": {"hidden": false}}')),
          'codex_strip_hidden removes exactly the hidden blocks, in order');

-- ---------------------------------------------------------------------------
-- record_parse_version: p_has_cover and validation (service_role)
-- ---------------------------------------------------------------------------
SET LOCAL ROLE service_role;
SELECT lives_ok($$
  SELECT * FROM public.record_parse_version('eeeeeeee-0000-4000-8000-000000000001', 1,
    public._t_book_manifest(), '0.1.0')
$$, 'the old 4-argument call still works');
SELECT is((SELECT parsed_cover_prefix FROM public.books WHERE id = 'eeeeeeee-0000-4000-8000-000000000001'),
          NULL, 'without p_has_cover the parsed cover stays unset');
SELECT throws_ok($$
  SELECT * FROM public.record_parse_version('eeeeeeee-0000-4000-8000-000000000001', 2,
    public._t_manifest(jsonb_build_array(public._t_block('bad id'))), '0.1.0', true)
$$, 'P0001', 'invalid_manifest', 'record_parse_version rejects a manifest that breaks section 2');
SELECT throws_ok($$
  SELECT * FROM public.record_parse_version('eeeeeeee-0000-4000-8000-000000000001', 2,
    public._t_manifest(jsonb_build_array(public._t_block('long', 'p', repeat('x', 20001)))), '0.1.0')
$$, 'P0001', 'invalid_manifest', 'record_parse_version rejects a block over 20 000 chars');
SELECT is((SELECT current_version FROM public.books WHERE id = 'eeeeeeee-0000-4000-8000-000000000001'),
          1, 'a rejected parse writes nothing');
SELECT lives_ok($$
  SELECT * FROM public.record_parse_version(p_book_id => 'eeeeeeee-0000-4000-8000-000000000001', p_version => 2,
    p_manifest => public._t_book_manifest(), p_parser_version => '0.2.0', p_has_cover => true)
$$, 'record_parse_version accepts p_has_cover => true (named arguments)');
SELECT is((SELECT parsed_cover_prefix FROM public.books WHERE id = 'eeeeeeee-0000-4000-8000-000000000001'),
          'p2', 'p_has_cover sets parsed_cover_prefix to the version''s folder');
SELECT lives_ok($$
  SELECT * FROM public.record_parse_version(p_book_id => 'ffffffff-0000-4000-8000-000000000001', p_version => 1,
    p_manifest => public._t_manifest(jsonb_build_array(public._t_block('f1'))), p_parser_version => '0.2.0')
$$, 'named-argument call without p_has_cover works (PostgREST shape)');
RESET ROLE;

-- ---------------------------------------------------------------------------
-- Slugs and server-only columns (as E)
-- ---------------------------------------------------------------------------
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"55555555-5555-4555-8555-555555555555","role":"authenticated"}', true);
SELECT lives_ok($$ UPDATE public.books SET slug = 'e-renamed' WHERE id = 'eeeeeeee-0000-4000-8000-000000000002' $$,
                'owner can change the slug of an unpublished book');
SELECT is((SELECT slug FROM public.books WHERE id = 'eeeeeeee-0000-4000-8000-000000000002'), 'e-renamed',
          'the new slug is stored');
SELECT throws_ok($$ UPDATE public.books SET slug = 'Bad Slug' WHERE id = 'eeeeeeee-0000-4000-8000-000000000002' $$,
                 'P0001', 'invalid_slug', 'an invalid slug is refused with invalid_slug');
SELECT throws_ok($$ UPDATE public.books SET slug = repeat('a', 201) WHERE id = 'eeeeeeee-0000-4000-8000-000000000002' $$,
                 'P0001', 'invalid_slug', 'a slug over 200 chars is refused');
SELECT throws_ok($$ UPDATE public.books SET slug = 'pub-f-one' WHERE id = 'eeeeeeee-0000-4000-8000-000000000002' $$,
                 'P0001', 'slug_taken', 'another user''s slug is refused with slug_taken');
SELECT throws_ok($$ UPDATE public.books SET slug = 'pub-e-one' WHERE id = 'eeeeeeee-0000-4000-8000-000000000002' $$,
                 'P0001', 'slug_taken', 'the owner''s other book''s slug is refused with slug_taken');
SELECT throws_ok($$ UPDATE public.books SET is_published = true WHERE id = 'eeeeeeee-0000-4000-8000-000000000001' $$,
                 '42501', NULL, 'owner cannot set is_published directly');
SELECT throws_ok($$ UPDATE public.books SET custom_cover_id = gen_random_uuid() WHERE id = 'eeeeeeee-0000-4000-8000-000000000001' $$,
                 '42501', NULL, 'owner cannot set custom_cover_id directly');
SELECT throws_ok($$ UPDATE public.books SET parsed_cover_prefix = 'p1' WHERE id = 'eeeeeeee-0000-4000-8000-000000000001' $$,
                 '42501', NULL, 'owner cannot set parsed_cover_prefix directly');
SELECT throws_ok($$
  INSERT INTO public.books (owner_id, title, slug, original_pdf_url, status, custom_cover_id)
  VALUES ('55555555-5555-4555-8555-555555555555', 'x', 'x-cover',
          'http://127.0.0.1:54321/storage/v1/object/public/raw_pdfs/55555555-5555-4555-8555-555555555555/x_77777777-7777-4777-8777-777777777777.pdf',
          'processing', gen_random_uuid())
$$, '42501', NULL, 'a new book cannot come with a custom cover id');
-- Another user's book: no row matches (RLS), nothing changes.
UPDATE public.books SET slug = 'stolen' WHERE id = 'ffffffff-0000-4000-8000-000000000001';
RESET ROLE;
SELECT is((SELECT slug FROM public.books WHERE id = 'ffffffff-0000-4000-8000-000000000001'), 'pub-f-one',
          'a user cannot rename another user''s book');

-- ---------------------------------------------------------------------------
-- Publishing (service_role, as the publish-book function does)
-- ---------------------------------------------------------------------------
SET LOCAL ROLE service_role;
SELECT throws_ok($$
  SELECT * FROM public.record_publication('eeeeeeee-0000-4000-8000-000000000001', 'a0000000-0000-4000-8000-000000000001',
    '66666666-6666-4666-8666-666666666666', 2, public._t_rev('eeeeeeee-0000-4000-8000-000000000001'), 'p2')
$$, 'P0001', 'not_found', 'record_publication refuses a user who does not own the book');
SELECT throws_ok($$
  SELECT * FROM public.record_publication('eeeeeeee-0000-4000-8000-000000000001', 'a0000000-0000-4000-8000-000000000001',
    '55555555-5555-4555-8555-555555555555', 2, public._t_rev('eeeeeeee-0000-4000-8000-000000000001') + 1000, 'p2')
$$, 'P0001', 'version_conflict', 'record_publication refuses a stale revision');
SELECT throws_ok($$
  SELECT * FROM public.record_publication('eeeeeeee-0000-4000-8000-000000000001', 'a0000000-0000-4000-8000-000000000001',
    '55555555-5555-4555-8555-555555555555', 1, public._t_rev('eeeeeeee-0000-4000-8000-000000000001'), 'p2')
$$, 'P0001', 'version_conflict', 'record_publication refuses a version that is not current');
SELECT throws_ok($$
  SELECT * FROM public.record_publication('eeeeeeee-0000-4000-8000-000000000001', 'a0000000-0000-4000-8000-000000000001',
    '55555555-5555-4555-8555-555555555555', 2, public._t_rev('eeeeeeee-0000-4000-8000-000000000001'), NULL)
$$, 'P0001', 'version_conflict', 'record_publication refuses a cover that is not the effective cover');
SELECT throws_ok($$
  SELECT * FROM public.record_publication('eeeeeeee-0000-4000-8000-000000000002', 'a0000000-0000-4000-8000-000000000002',
    '55555555-5555-4555-8555-555555555555', 1, 1, NULL)
$$, 'P0001', 'version_conflict', 'a book without a current version cannot be published');
SELECT results_eq($$
  SELECT id, version, slug, previous_id FROM public.record_publication('eeeeeeee-0000-4000-8000-000000000001',
    'a0000000-0000-4000-8000-000000000001', '55555555-5555-4555-8555-555555555555', 2,
    public._t_rev('eeeeeeee-0000-4000-8000-000000000001'), 'p2')
$$, $$ VALUES ('a0000000-0000-4000-8000-000000000001'::uuid, 2, 'pub-e-one'::text, NULL::uuid) $$,
'record_publication publishes the current version');
RESET ROLE;

SELECT results_eq($$ SELECT is_published, current_publication FROM public.books
                      WHERE id = 'eeeeeeee-0000-4000-8000-000000000001' $$,
                  $$ VALUES (true, 'a0000000-0000-4000-8000-000000000001'::uuid) $$,
                  'the book is published and points at its publication');
SELECT results_eq($$ SELECT version, cover, published_by FROM public.publications
                      WHERE book_id = 'eeeeeeee-0000-4000-8000-000000000001' $$,
                  $$ VALUES (2, true, '55555555-5555-4555-8555-555555555555'::uuid) $$,
                  'the publication records version, cover and publisher');
SELECT is((SELECT jsonb_agg(e.b ->> 'id') FROM public.publications p,
                  jsonb_array_elements(p.manifest -> 'blocks') e(b)
            WHERE p.book_id = 'eeeeeeee-0000-4000-8000-000000000001'),
          '["p1", "i1", "p2"]'::jsonb, 'hidden blocks never reach the frozen copy');
SELECT is((SELECT manifest #>> '{meta,title}' FROM public.publications
            WHERE book_id = 'eeeeeeee-0000-4000-8000-000000000001'),
          'E one', 'the frozen meta comes from the book settings at publish time');
SELECT is((SELECT manifest #>> '{blocks,1,src}' FROM public.publications
            WHERE book_id = 'eeeeeeee-0000-4000-8000-000000000001'),
          'assets/img1.webp', 'image srcs stay relative in the frozen copy');

-- Republish replaces the row and reports the previous id.
SET LOCAL ROLE service_role;
SELECT results_eq($$
  SELECT id, previous_id FROM public.record_publication('eeeeeeee-0000-4000-8000-000000000001',
    'a0000000-0000-4000-8000-000000000003', '55555555-5555-4555-8555-555555555555', 2,
    public._t_rev('eeeeeeee-0000-4000-8000-000000000001'), 'p2')
$$, $$ VALUES ('a0000000-0000-4000-8000-000000000003'::uuid, 'a0000000-0000-4000-8000-000000000001'::uuid) $$,
'republishing returns the previous publication id');
SELECT is((SELECT count(*)::int FROM public.publications WHERE book_id = 'eeeeeeee-0000-4000-8000-000000000001'),
          1, 'at most one publication per book');
SELECT throws_ok($$ DELETE FROM public.publications WHERE book_id = 'eeeeeeee-0000-4000-8000-000000000001' $$,
                 '23514', NULL, 'a publication cannot be removed behind a published book''s back');
RESET ROLE;

-- ---------------------------------------------------------------------------
-- Owner and other users while published
-- ---------------------------------------------------------------------------
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"55555555-5555-4555-8555-555555555555","role":"authenticated"}', true);
SELECT throws_ok($$ UPDATE public.books SET slug = 'e-new' WHERE id = 'eeeeeeee-0000-4000-8000-000000000001' $$,
                 'P0001', 'not_allowed', 'the slug cannot change while the book is published');
SELECT throws_ok($$ UPDATE public.books SET is_published = false WHERE id = 'eeeeeeee-0000-4000-8000-000000000001' $$,
                 '42501', NULL, 'owner cannot unpublish by writing is_published');
SELECT is((SELECT count(*)::int FROM public.publications WHERE book_id = 'eeeeeeee-0000-4000-8000-000000000001'),
          1, 'owner reads their own publication');

-- An edit after publishing never changes the published version in place:
-- save twice; the second save would normally coalesce.
SELECT results_eq($$
  SELECT version FROM public.save_manifest('eeeeeeee-0000-4000-8000-000000000001',
    public._t_rev('eeeeeeee-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('p1', 'p', 'edited after publishing'))))
$$, $$ VALUES (3) $$, 'a save after publishing creates a new version');
RESET ROLE;

-- Publish version 3 (an edit by E), then save again within the coalescing window.
SET LOCAL ROLE service_role;
SELECT lives_ok($$
  SELECT * FROM public.record_publication('eeeeeeee-0000-4000-8000-000000000001',
    'a0000000-0000-4000-8000-000000000004', '55555555-5555-4555-8555-555555555555', 3,
    public._t_rev('eeeeeeee-0000-4000-8000-000000000001'), 'p2')
$$, 'publishing an edit version works');
RESET ROLE;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"55555555-5555-4555-8555-555555555555","role":"authenticated"}', true);
SELECT results_eq($$
  SELECT version FROM public.save_manifest('eeeeeeee-0000-4000-8000-000000000001',
    public._t_rev('eeeeeeee-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('p1', 'p', 'second edit'))))
$$, $$ VALUES (4) $$, 'a save does not coalesce into the published edit version');
SELECT is((SELECT manifest #>> '{blocks,0,content}' FROM public.publications
            WHERE book_id = 'eeeeeeee-0000-4000-8000-000000000001'),
          'edited after publishing', 'the publication keeps its frozen content');
SELECT lives_ok($$ UPDATE public.books SET title = 'E one, renamed later' WHERE id = 'eeeeeeee-0000-4000-8000-000000000001' $$,
                'owner can still edit settings while published');

-- User F
SELECT set_config('request.jwt.claims',
                  '{"sub":"66666666-6666-4666-8666-666666666666","role":"authenticated"}', true);
SELECT is((SELECT count(*)::int FROM public.books WHERE id = 'eeeeeeee-0000-4000-8000-000000000001'),
          0, 'another user cannot read a published book''s row');
SELECT is((SELECT count(*)::int FROM public.publications), 0, 'another user cannot read publications');
SELECT is((SELECT count(*)::int FROM public.codex_manifests WHERE book_id = 'eeeeeeee-0000-4000-8000-000000000001'),
          0, 'another user cannot read a published book''s live manifest');
SELECT throws_ok($$ SELECT public.set_custom_cover('eeeeeeee-0000-4000-8000-000000000001', NULL) $$,
                 'P0001', 'not_found', 'another user cannot change the cover');
RESET ROLE;

-- ---------------------------------------------------------------------------
-- Public reads (anon)
-- ---------------------------------------------------------------------------
SET LOCAL ROLE anon;
SELECT set_config('request.jwt.claims', '{"role":"anon"}', true);
SELECT results_eq($$
  SELECT r ->> 'book_id', r ->> 'publication_id', r ->> 'slug', (r ->> 'has_cover')::boolean, r ->> 'asset_base',
         (r ->> 'published_at') IS NOT NULL
    FROM (SELECT public.get_published_book('pub-e-one') AS r) s
$$, $$ VALUES ('eeeeeeee-0000-4000-8000-000000000001'::text, 'a0000000-0000-4000-8000-000000000004'::text,
               'pub-e-one'::text, true,
               'published/eeeeeeee-0000-4000-8000-000000000001/a0000000-0000-4000-8000-000000000004/'::text, true) $$,
'anon reads a published book by slug');
SELECT is(public.get_published_book('pub-e-one') #>> '{manifest,blocks,0,content}', 'edited after publishing',
          'get_published_book returns the frozen manifest, not the live one');
SELECT is(public.get_published_book('e-renamed'), NULL, 'an unpublished slug gives NULL');
SELECT is(public.get_published_book('no-such-book'), NULL, 'an unknown slug gives NULL (same answer)');
SELECT is(public.get_published_book(NULL), NULL, 'a NULL slug gives NULL');
SELECT results_eq($$ SELECT id, title, publication_id, has_cover FROM public.published_books ORDER BY id $$,
                  $$ VALUES ('eeeeeeee-0000-4000-8000-000000000001'::uuid, 'E one'::text,
                             'a0000000-0000-4000-8000-000000000004'::uuid, true) $$,
                  'published_books lists published books with the frozen title and the publication');
SELECT ok((SELECT published_at IS NOT NULL FROM public.published_books), 'published_books has published_at');
SELECT throws_ok($$ SELECT * FROM public.codex_manifests $$, '42501', NULL,
                 'anon cannot read codex_manifests, even of a published book');
SELECT throws_ok($$ SELECT * FROM public.widgets $$, '42501', NULL, 'anon cannot read widgets');
SELECT throws_ok($$ SELECT * FROM public.publications $$, '42501', NULL, 'anon cannot read publications');
SELECT throws_ok($$ SELECT * FROM public.books WHERE id = 'eeeeeeee-0000-4000-8000-000000000001' $$,
                 '42501', NULL, 'anon cannot read books, even a published one');
SELECT throws_ok($$ SELECT * FROM public.manifest_versions $$, '42501', NULL, 'anon cannot read manifest_versions');
SELECT throws_ok($$
  INSERT INTO storage.objects (bucket_id, name)
  VALUES ('published', 'eeeeeeee-0000-4000-8000-000000000001/a0000000-0000-4000-8000-000000000004/assets/x.webp')
$$, '42501', NULL, 'anon cannot write to the published bucket');
SELECT throws_ok($$ SELECT public.take_publish_slot('55555555-5555-4555-8555-555555555555') $$,
                 '42501', NULL, 'anon cannot execute take_publish_slot');
SELECT throws_ok($$ SELECT public.set_custom_cover('eeeeeeee-0000-4000-8000-000000000001', NULL) $$,
                 '42501', NULL, 'anon cannot execute set_custom_cover');
RESET ROLE;

-- authenticated cannot write to published either.
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"55555555-5555-4555-8555-555555555555","role":"authenticated"}', true);
SELECT throws_ok($$
  INSERT INTO storage.objects (bucket_id, name)
  VALUES ('published', 'eeeeeeee-0000-4000-8000-000000000001/a0000000-0000-4000-8000-000000000004/assets/x.webp')
$$, '42501', NULL, 'the owner cannot write to the published bucket');
SELECT throws_ok($$
  SELECT * FROM public.record_publication('eeeeeeee-0000-4000-8000-000000000001', gen_random_uuid(),
    '55555555-5555-4555-8555-555555555555', 4, 1, 'p2')
$$, '42501', NULL, 'the owner cannot call record_publication directly');
SELECT throws_ok($$ SELECT public.clear_publication('eeeeeeee-0000-4000-8000-000000000001', '55555555-5555-4555-8555-555555555555') $$,
                 '42501', NULL, 'the owner cannot call clear_publication directly');

-- ---------------------------------------------------------------------------
-- Custom covers (as E)
-- ---------------------------------------------------------------------------
SELECT lives_ok($$
  INSERT INTO storage.objects (bucket_id, name, metadata)
  VALUES ('book_images', '55555555-5555-4555-8555-555555555555/eeeeeeee-0000-4000-8000-000000000001/covers/c0000000-0000-4000-8000-000000000001.webp',
          '{"size": 120000, "mimetype": "image/webp"}'),
         ('book_images', '55555555-5555-4555-8555-555555555555/eeeeeeee-0000-4000-8000-000000000001/covers/c0000000-0000-4000-8000-000000000001-192.png',
          '{"size": 9000, "mimetype": "image/png"}'),
         ('book_images', '55555555-5555-4555-8555-555555555555/eeeeeeee-0000-4000-8000-000000000001/covers/c0000000-0000-4000-8000-000000000001-512.png',
          '{"size": 40000, "mimetype": "image/png"}')
$$, 'owner uploads the three custom cover files');
SELECT throws_ok($$
  INSERT INTO storage.objects (bucket_id, name, metadata)
  VALUES ('book_images', '55555555-5555-4555-8555-555555555555/eeeeeeee-0000-4000-8000-000000000001/p1/evil.webp',
          '{"size": 100, "mimetype": "image/webp"}')
$$, '42501', NULL, 'owner still cannot upload outside covers/');
SELECT throws_ok($$
  INSERT INTO storage.objects (bucket_id, name, metadata)
  VALUES ('book_images', '55555555-5555-4555-8555-555555555555/eeeeeeee-0000-4000-8000-000000000001/covers/evil.html',
          '{"size": 100, "mimetype": "image/webp"}')
$$, '42501', NULL, 'cover file names must be <uuid>.webp / -192.png / -512.png');
SELECT throws_ok($$
  INSERT INTO storage.objects (bucket_id, name, metadata)
  VALUES ('book_images', '55555555-5555-4555-8555-555555555555/ffffffff-0000-4000-8000-000000000001/covers/c0000000-0000-4000-8000-000000000002.webp',
          '{"size": 100, "mimetype": "image/webp"}')
$$, '42501', NULL, 'owner cannot upload a cover for another user''s book (even in their own folder)');
SELECT throws_ok($$
  INSERT INTO storage.objects (bucket_id, name, metadata)
  VALUES ('book_images', '66666666-6666-4666-8666-666666666666/ffffffff-0000-4000-8000-000000000001/covers/c0000000-0000-4000-8000-000000000002.webp',
          '{"size": 100, "mimetype": "image/webp"}')
$$, '42501', NULL, 'owner cannot upload into another user''s folder');
SELECT throws_ok($$
  INSERT INTO storage.objects (bucket_id, name, metadata)
  VALUES ('book_images', '55555555-5555-4555-8555-555555555555/eeeeeeee-0000-4000-8000-000000000001/covers/c0000000-0000-4000-8000-000000000003.webp',
          '{"size": 6000000, "mimetype": "image/webp"}')
$$, '42501', NULL, 'cover files over 5 MB are refused');
SELECT throws_ok($$
  INSERT INTO storage.objects (bucket_id, name, metadata)
  VALUES ('book_images', '55555555-5555-4555-8555-555555555555/eeeeeeee-0000-4000-8000-000000000001/covers/c0000000-0000-4000-8000-000000000003.webp',
          '{"size": 100, "mimetype": "image/svg+xml"}')
$$, '42501', NULL, 'cover files must be webp, png or jpeg');
SELECT throws_ok($$ SELECT public.set_custom_cover('eeeeeeee-0000-4000-8000-000000000001', 'c0000000-0000-4000-8000-000000000009') $$,
                 'P0001', 'invalid_file', 'set_custom_cover refuses a cover whose files do not exist');
SELECT lives_ok($$ SELECT public.set_custom_cover('eeeeeeee-0000-4000-8000-000000000001', 'c0000000-0000-4000-8000-000000000001') $$,
                'set_custom_cover accepts a complete upload');
SELECT is((SELECT custom_cover_id FROM public.books WHERE id = 'eeeeeeee-0000-4000-8000-000000000001'),
          'c0000000-0000-4000-8000-000000000001'::uuid, 'the custom cover id is stored');
RESET ROLE;

-- A cover file that is too large (metadata as Storage records it) is refused by set_custom_cover.
INSERT INTO storage.objects (bucket_id, name, metadata)
VALUES ('book_images', '55555555-5555-4555-8555-555555555555/eeeeeeee-0000-4000-8000-000000000002/covers/c0000000-0000-4000-8000-000000000005.webp',
        '{"size": 6000000, "mimetype": "image/webp"}'),
       ('book_images', '55555555-5555-4555-8555-555555555555/eeeeeeee-0000-4000-8000-000000000002/covers/c0000000-0000-4000-8000-000000000005-192.png',
        '{"size": 100, "mimetype": "image/png"}'),
       ('book_images', '55555555-5555-4555-8555-555555555555/eeeeeeee-0000-4000-8000-000000000002/covers/c0000000-0000-4000-8000-000000000005-512.png',
        '{"size": 100, "mimetype": "image/png"}');
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"55555555-5555-4555-8555-555555555555","role":"authenticated"}', true);
SELECT throws_ok($$ SELECT public.set_custom_cover('eeeeeeee-0000-4000-8000-000000000002', 'c0000000-0000-4000-8000-000000000005') $$,
                 'P0001', 'invalid_file', 'set_custom_cover refuses a cover file over 5 MB');
RESET ROLE;

-- The cover changed: publishing with the old (parsed) cover key is a conflict,
-- with the custom one it works.
SET LOCAL ROLE service_role;
SELECT throws_ok($$
  SELECT * FROM public.record_publication('eeeeeeee-0000-4000-8000-000000000001', 'a0000000-0000-4000-8000-000000000005',
    '55555555-5555-4555-8555-555555555555', 4, public._t_rev('eeeeeeee-0000-4000-8000-000000000001'), 'p2')
$$, 'P0001', 'version_conflict', 'a publish prepared with the old cover is refused');
SELECT lives_ok($$
  SELECT * FROM public.record_publication('eeeeeeee-0000-4000-8000-000000000001', 'a0000000-0000-4000-8000-000000000005',
    '55555555-5555-4555-8555-555555555555', 4, public._t_rev('eeeeeeee-0000-4000-8000-000000000001'),
    'covers/c0000000-0000-4000-8000-000000000001')
$$, 'publishing with the custom cover key works');
RESET ROLE;

SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"55555555-5555-4555-8555-555555555555","role":"authenticated"}', true);
SELECT lives_ok($$ SELECT public.set_custom_cover('eeeeeeee-0000-4000-8000-000000000001', NULL) $$,
                'set_custom_cover(NULL) clears the custom cover');
SELECT is((SELECT custom_cover_id FROM public.books WHERE id = 'eeeeeeee-0000-4000-8000-000000000001'),
          NULL, 'custom_cover_id is cleared');
RESET ROLE;

-- ---------------------------------------------------------------------------
-- Unpublishing (service_role)
-- ---------------------------------------------------------------------------
SET LOCAL ROLE service_role;
SELECT throws_ok($$ SELECT public.clear_publication('eeeeeeee-0000-4000-8000-000000000001', '66666666-6666-4666-8666-666666666666') $$,
                 'P0001', 'not_found', 'clear_publication refuses a user who does not own the book');
SELECT is(public.clear_publication('eeeeeeee-0000-4000-8000-000000000001', '55555555-5555-4555-8555-555555555555'),
          'a0000000-0000-4000-8000-000000000005'::uuid, 'clear_publication returns the removed publication id');
SELECT is(public.clear_publication('eeeeeeee-0000-4000-8000-000000000001', '55555555-5555-4555-8555-555555555555'),
          NULL, 'clear_publication on an unpublished book returns NULL');
RESET ROLE;
SELECT results_eq($$ SELECT is_published, current_publication,
                            (SELECT count(*)::int FROM public.publications p WHERE p.book_id = b.id)
                       FROM public.books b WHERE b.id = 'eeeeeeee-0000-4000-8000-000000000001' $$,
                  $$ VALUES (false, NULL::uuid, 0) $$, 'the book is private again and the publication is gone');
SET LOCAL ROLE anon;
SELECT set_config('request.jwt.claims', '{"role":"anon"}', true);
SELECT is(public.get_published_book('pub-e-one'), NULL, 'an unpublished book is no longer readable');
SELECT is((SELECT count(*)::int FROM public.published_books), 0, 'published_books is empty again');
RESET ROLE;

-- ---------------------------------------------------------------------------
-- Rate limit: 20 publish/unpublish calls per user per hour
-- ---------------------------------------------------------------------------
SET LOCAL ROLE service_role;
SELECT lives_ok($$ SELECT count(*) FROM (SELECT public.take_publish_slot('66666666-6666-4666-8666-666666666666')
                                            FROM generate_series(1, 20)) s $$,
                '20 calls in an hour are allowed');
SELECT throws_ok($$ SELECT public.take_publish_slot('66666666-6666-4666-8666-666666666666') $$,
                 'P0001', 'rate_limited', 'the 21st call in the hour is rate limited');
SELECT lives_ok($$ SELECT public.take_publish_slot('55555555-5555-4555-8555-555555555555') $$,
                'the limit is per user');
SELECT throws_ok($$ SELECT public.take_publish_slot('77777777-7777-4777-8777-777777777777') $$,
                 'P0001', 'not_found', 'an unknown user id is refused');
RESET ROLE;
UPDATE private.publish_rate SET window_start = now() - interval '61 minutes'
 WHERE user_id = '66666666-6666-4666-8666-666666666666';
SET LOCAL ROLE service_role;
SELECT lives_ok($$ SELECT public.take_publish_slot('66666666-6666-4666-8666-666666666666') $$,
                'a new window starts after an hour');
RESET ROLE;

-- ---------------------------------------------------------------------------
-- Deleting a published book
-- ---------------------------------------------------------------------------
SET LOCAL ROLE service_role;
SELECT * FROM public.record_publication('eeeeeeee-0000-4000-8000-000000000001', 'a0000000-0000-4000-8000-000000000006',
    '55555555-5555-4555-8555-555555555555', 4, public._t_rev('eeeeeeee-0000-4000-8000-000000000001'), 'p2');
RESET ROLE;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"55555555-5555-4555-8555-555555555555","role":"authenticated"}', true);
SELECT lives_ok($$ DELETE FROM public.books WHERE id = 'eeeeeeee-0000-4000-8000-000000000001' $$,
                'the owner can delete a published book');
RESET ROLE;
SELECT is((SELECT count(*)::int FROM public.publications WHERE id = 'a0000000-0000-4000-8000-000000000006'),
          0, 'deleting the book removes its publication');

SELECT * FROM finish();
ROLLBACK;
