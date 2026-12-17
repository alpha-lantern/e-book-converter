-- pgTAP tests for supabase/migrations/20261216000000_manifest_versions.sql
-- (manifest versions, save_manifest / restore_version / record_parse_version,
-- book_images bucket, published_books, enhancer_consent).
-- Run locally with: supabase test db
-- Everything runs in one transaction and is rolled back.

BEGIN;
CREATE EXTENSION IF NOT EXISTS pgtap WITH SCHEMA extensions;

SELECT plan(103);

-- ---------------------------------------------------------------------------
-- Fixtures (as postgres)
-- ---------------------------------------------------------------------------
-- User A: 11111111-..., user B: 22222222-...
INSERT INTO auth.users (id, email, aud, role)
VALUES ('11111111-1111-4111-8111-111111111111', 'a@example.test', 'authenticated', 'authenticated'),
       ('22222222-2222-4222-8222-222222222222', 'b@example.test', 'authenticated', 'authenticated');

INSERT INTO public.books (id, owner_id, title, slug, status, is_published)
VALUES ('aaaaaaaa-0000-4000-8000-000000000001', '11111111-1111-4111-8111-111111111111', 'A one', 'mv-a-one', 'processing', false),
       ('aaaaaaaa-0000-4000-8000-000000000003', '11111111-1111-4111-8111-111111111111', 'A three', 'mv-a-three', 'completed', false),
       ('bbbbbbbb-0000-4000-8000-000000000001', '22222222-2222-4222-8222-222222222222', 'B one', 'mv-b-one', 'completed', false),
       ('bbbbbbbb-0000-4000-8000-000000000002', '22222222-2222-4222-8222-222222222222', 'B two', 'mv-b-two', 'completed', false);

-- Helpers (rolled back with the test).
CREATE FUNCTION public._t_block(p_id text, p_type text DEFAULT 'p', p_content text DEFAULT 'text',
                                p_extra jsonb DEFAULT '{}'::jsonb)
RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
    SELECT jsonb_build_object('id', p_id, 'type', p_type, 'content', p_content,
                              'bbox', jsonb_build_object('x0', 0, 'y0', 0, 'x1', 0, 'y1', 0)) || p_extra
$$;
CREATE FUNCTION public._t_manifest(p_blocks jsonb, p_title text DEFAULT 'PDF title')
RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
    SELECT jsonb_build_object('meta', jsonb_build_object('title', p_title, 'author', 'Ann', 'base_size', 12),
                              'blocks', p_blocks)
$$;
-- Revision of the book's current version (RLS applies to the caller).
CREATE FUNCTION public._t_rev(p_book uuid)
RETURNS bigint LANGUAGE sql STABLE AS $$
    SELECT mv.revision FROM public.manifest_versions mv
      JOIN public.books b ON b.id = mv.book_id AND mv.version = b.current_version
     WHERE b.id = p_book
$$;
GRANT EXECUTE ON FUNCTION public._t_block(text, text, text, jsonb), public._t_manifest(jsonb, text),
                          public._t_rev(uuid) TO anon, authenticated, service_role;

-- ---------------------------------------------------------------------------
-- Static checks
-- ---------------------------------------------------------------------------
SELECT has_extension('extensions', 'pg_jsonschema', 'pg_jsonschema is installed');
SELECT ok(NOT has_function_privilege('anon', 'public.save_manifest(uuid,bigint,jsonb)', 'EXECUTE'),
          'anon cannot execute save_manifest');
SELECT ok(has_function_privilege('authenticated', 'public.save_manifest(uuid,bigint,jsonb)', 'EXECUTE'),
          'authenticated can execute save_manifest');
SELECT ok(has_function_privilege('authenticated', 'public.restore_version(uuid,integer,bigint)', 'EXECUTE'),
          'authenticated can execute restore_version');
SELECT ok(NOT has_function_privilege('authenticated', 'public.record_parse_version(uuid,integer,jsonb,text,boolean)', 'EXECUTE'),
          'authenticated cannot execute record_parse_version');
SELECT ok(has_function_privilege('service_role', 'public.record_parse_version(uuid,integer,jsonb,text,boolean)', 'EXECUTE'),
          'service_role can execute record_parse_version');
SELECT ok(NOT has_table_privilege('anon', 'public.books', 'SELECT'), 'anon has no SELECT on books');
SELECT ok(has_table_privilege('anon', 'public.published_books', 'SELECT'), 'anon can SELECT published_books');
SELECT ok(NOT has_table_privilege('authenticated', 'public.manifest_versions', 'INSERT')
          AND NOT has_table_privilege('authenticated', 'public.manifest_versions', 'UPDATE')
          AND NOT has_table_privilege('authenticated', 'public.manifest_versions', 'DELETE'),
          'authenticated has no write privileges on manifest_versions');
SELECT ok(has_column_privilege('authenticated', 'public.books', 'enhancer_consent', 'UPDATE'),
          'authenticated can update books.enhancer_consent');
SELECT ok(NOT has_column_privilege('authenticated', 'public.books', 'current_version', 'UPDATE')
          AND NOT has_column_privilege('authenticated', 'public.books', 'status_detail', 'UPDATE'),
          'authenticated cannot update books.current_version / status_detail');
SELECT results_eq($$ SELECT public, file_size_limit, allowed_mime_types FROM storage.buckets WHERE id = 'book_images' $$,
                  $$ VALUES (false, 10485760::bigint, ARRAY['image/webp', 'image/png', 'image/jpeg']) $$,
                  'book_images is private, 10 MiB, webp/png/jpeg only');
SELECT ok(EXISTS (SELECT 1 FROM pg_publication_tables
                   WHERE pubname = 'supabase_realtime' AND schemaname = 'public' AND tablename = 'books'),
          'books is in the supabase_realtime publication');
SELECT is(public.codex_manifest_schema()::jsonb #>> '{$defs,CodexBlock,properties,id,pattern}',
          '^[A-Za-z0-9_-]{1,64}$', 'embedded schema uses the section 2 block id pattern');
SELECT hasnt_column('public', 'published_books', 'owner_id', 'published_books does not expose owner_id');

-- pg_jsonschema itself (the explicit checks in codex_manifest_problem run first,
-- so these call the schema directly to prove if/then, patterns and maxLength work).
SELECT ok(extensions.jsonb_matches_schema(public.codex_manifest_schema(), public._t_manifest(jsonb_build_array(
            public._t_block('w', 'widget', '', '{"properties": {"kind": "youtube", "video_id": "dQw4w9WgXcQ"}}')))),
          'pg_jsonschema accepts a YouTube widget');
SELECT ok(NOT extensions.jsonb_matches_schema(public.codex_manifest_schema(), public._t_manifest(jsonb_build_array(
            public._t_block('w', 'widget', '', '{"properties": {"kind": "vimeo", "video_id": "dQw4w9WgXcQ"}}')))),
          'pg_jsonschema if/then rejects a non-YouTube widget');
SELECT ok(NOT extensions.jsonb_matches_schema(public.codex_manifest_schema(), public._t_manifest(jsonb_build_array(
            public._t_block('w', 'widget', '', '{"properties": {"kind": "youtube", "video_id": "dQw4w9WgXcQ", "autoplay": 1}}')))),
          'pg_jsonschema if/then rejects extra widget properties');
SELECT ok(NOT extensions.jsonb_matches_schema(public.codex_manifest_schema(), public._t_manifest(jsonb_build_array(
            public._t_block('w', 'widget', 'x', '{"properties": {"kind": "youtube", "video_id": "dQw4w9WgXcQ"}}')))),
          'pg_jsonschema if/then rejects widget content');
SELECT ok(extensions.jsonb_matches_schema(public.codex_manifest_schema(), public._t_manifest(jsonb_build_array(
            public._t_block('p', 'p', 'x', '{"properties": {"kind": "vimeo"}}')))),
          'pg_jsonschema: widget rules do not apply to other block types');
SELECT ok(NOT extensions.jsonb_matches_schema(public.codex_manifest_schema(), public._t_manifest(jsonb_build_array(
            public._t_block('i', 'image', '', '{"src": "https://evil.example/a.webp"}')))),
          'pg_jsonschema enforces the image src pattern');
SELECT ok(NOT extensions.jsonb_matches_schema(public.codex_manifest_schema(), public._t_manifest(jsonb_build_array(
            public._t_block('a b')))),
          'pg_jsonschema enforces the block id pattern');
SELECT ok(NOT extensions.jsonb_matches_schema(public.codex_manifest_schema(), public._t_manifest(jsonb_build_array(
            public._t_block('i', 'image', '', jsonb_build_object('src', 'assets/a.webp', 'alt', repeat('a', 501)))))),
          'pg_jsonschema enforces alt maxLength');

-- ---------------------------------------------------------------------------
-- Parser commit (service_role)
-- ---------------------------------------------------------------------------
SET LOCAL ROLE service_role;
SELECT lives_ok($$
  SELECT * FROM public.record_parse_version('aaaaaaaa-0000-4000-8000-000000000001', 1,
    public._t_manifest(jsonb_build_array(public._t_block('p1'), public._t_block('p2', 'p', 'second'))), '0.1.0')
$$, 'service_role records parse version 1');
SELECT throws_ok($$
  SELECT * FROM public.record_parse_version('aaaaaaaa-0000-4000-8000-000000000001', 1,
    public._t_manifest('[]'::jsonb), '0.1.0')
$$, 'P0001', 'version_conflict', 'record_parse_version rejects a version number that is taken');
SELECT lives_ok($$
  SELECT * FROM public.record_parse_version('bbbbbbbb-0000-4000-8000-000000000001', 1,
    public._t_manifest(jsonb_build_array(public._t_block('b1'))), '0.1.0')
$$, 'service_role records B''s parse version');
RESET ROLE;
-- B one is published (phase 3: a published book always has its publication).
INSERT INTO public.publications (id, book_id, version, manifest)
SELECT 'b0000000-0000-4000-8000-000000000001', mv.book_id, mv.version, mv.manifest
  FROM public.manifest_versions mv WHERE mv.book_id = 'bbbbbbbb-0000-4000-8000-000000000001' AND mv.version = 1;
UPDATE public.books SET is_published = true, current_publication = 'b0000000-0000-4000-8000-000000000001'
 WHERE id = 'bbbbbbbb-0000-4000-8000-000000000001';

SELECT results_eq($$ SELECT current_version, status::text, status_detail FROM public.books
                      WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001' $$,
                  $$ VALUES (1, 'completed'::text, NULL::text) $$,
                  'parse sets current_version, status completed and clears status_detail');
SELECT results_eq($$ SELECT source, asset_prefix, base_version, created_by FROM public.manifest_versions
                      WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001' AND version = 1 $$,
                  $$ VALUES ('parse'::text, 'p1'::text, NULL::int, NULL::uuid) $$,
                  'parse version has source parse and asset_prefix p1');
SELECT is((SELECT cm.manifest_data FROM public.codex_manifests cm WHERE cm.book_id = 'aaaaaaaa-0000-4000-8000-000000000001'),
          (SELECT mv.manifest FROM public.manifest_versions mv
            WHERE mv.book_id = 'aaaaaaaa-0000-4000-8000-000000000001' AND mv.version = 1),
          'codex_manifests is a copy of the current version');
SELECT is((SELECT mv.manifest #>> '{meta,title}' FROM public.manifest_versions mv
            WHERE mv.book_id = 'aaaaaaaa-0000-4000-8000-000000000001' AND mv.version = 1),
          'A one', 'books.title wins over the parsed PDF title');

-- ---------------------------------------------------------------------------
-- As user A: saves
-- ---------------------------------------------------------------------------
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);

SELECT is((SELECT count(*)::int FROM public.manifest_versions WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001'),
          1, 'owner reads their versions');
SELECT is((SELECT count(*)::int FROM public.manifest_versions WHERE book_id = 'bbbbbbbb-0000-4000-8000-000000000001'),
          0, 'owner cannot read another user''s versions (even of a published book)');

SELECT results_eq($$
  SELECT version FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('p1', 'p', 'edited'), public._t_block('p2'))))
$$, $$ VALUES (2) $$, 'owner saves: a new edit version 2 is created');
SELECT results_eq($$ SELECT source, base_version, asset_prefix, created_by FROM public.manifest_versions
                      WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001' AND version = 2 $$,
                  $$ VALUES ('edit'::text, 1, 'p1'::text, '11111111-1111-4111-8111-111111111111'::uuid) $$,
                  'edit version records base_version, asset_prefix and created_by');
SELECT is((SELECT current_version FROM public.books WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001'),
          2, 'the edit becomes the current version');
SELECT is((SELECT manifest_data #>> '{blocks,0,content}' FROM public.codex_manifests
            WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001'),
          'edited', 'save keeps codex_manifests in sync');

-- Coalescing: capture the revision, save again within 15 minutes.
SELECT set_config('t.rev', public._t_rev('aaaaaaaa-0000-4000-8000-000000000001')::text, true);
SELECT results_eq($$
  SELECT version FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('p1', 'p', 'edited again'), public._t_block('p2')),
                       'Editor title'))
$$, $$ VALUES (2) $$, 'a second save within 15 minutes updates version 2 in place');
SELECT is((SELECT count(*)::int FROM public.manifest_versions WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001'),
          2, 'coalescing does not add a version');
SELECT isnt(public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'), current_setting('t.rev')::bigint,
            'coalescing changes the revision');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    current_setting('t.rev')::bigint, public._t_manifest(jsonb_build_array(public._t_block('p1'))))
$$, 'P0001', 'version_conflict', 'saving with a stale revision fails with version_conflict');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001', NULL,
    public._t_manifest(jsonb_build_array(public._t_block('p1'))))
$$, 'P0001', 'version_conflict', 'saving without a base revision fails with version_conflict');
SELECT is((SELECT manifest #>> '{meta,title}' FROM public.manifest_versions
            WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001' AND version = 2),
          'A one', 'books.title wins over meta.title sent by the editor');

-- The other direction: renaming the book updates the public copy only.
SELECT set_config('t.rev', public._t_rev('aaaaaaaa-0000-4000-8000-000000000001')::text, true);
UPDATE public.books SET title = 'A renamed' WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001';
SELECT is((SELECT manifest_data #>> '{meta,title}' FROM public.codex_manifests
            WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001'),
          'A renamed', 'renaming the book updates codex_manifests meta');
SELECT is(public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'), current_setting('t.rev')::bigint,
          'renaming the book does not change the current version''s revision');
SELECT results_eq($$
  SELECT manifest #>> '{meta,title}', manifest #>> '{blocks,0,content}' FROM public.manifest_versions
   WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001'
     AND version = (SELECT current_version FROM public.books WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001')
$$, $$ VALUES ('A one'::text, 'edited again'::text) $$,
  'the trigger does not overwrite the saved version (its meta is refreshed on the next save)');

-- Invalid manifests ----------------------------------------------------------
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'), '{"blocks": []}'::jsonb)
$$, 'P0001', 'invalid_manifest', 'schema: a manifest without meta is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('x1', 'video'))))
$$, 'P0001', 'invalid_manifest', 'schema: an unknown block type is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('x1') - 'id')))
$$, 'P0001', 'invalid_manifest', 'a block without id is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block(''))))
$$, 'P0001', 'invalid_manifest', 'an empty block id is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block(repeat('a', 65)))))
$$, 'P0001', 'invalid_manifest', 'a block id longer than 64 chars is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('a b'))))
$$, 'P0001', 'invalid_manifest', 'a block id with invalid characters is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('dup'), public._t_block('dup'))))
$$, 'P0001', 'invalid_manifest', 'duplicate block ids are rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('i1', 'image', '',
      '{"src": "https://evil.example/x.webp"}'))))
$$, 'P0001', 'invalid_manifest', 'an absolute image src is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('i1', 'image', '',
      '{"src": "assets/../other/x.webp"}'))))
$$, 'P0001', 'invalid_manifest', 'an image src outside assets/ is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('i1', 'image', '',
      '{"src": "assets/x.svg"}'))))
$$, 'P0001', 'invalid_manifest', 'an image src with a non-raster extension is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('i1', 'image', '',
      jsonb_build_object('src', 'assets/x.webp', 'alt', repeat('a', 501))))))
$$, 'P0001', 'invalid_manifest', 'alt text over 500 chars is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('w1', 'widget', '',
      '{"properties": {"kind": "vimeo", "video_id": "dQw4w9WgXcQ"}}'))))
$$, 'P0001', 'invalid_manifest', 'a non-YouTube widget is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('w1', 'widget', '',
      '{"properties": {"kind": "youtube", "video_id": "dQw4w9WgXcQ", "autoplay": true}}'))))
$$, 'P0001', 'invalid_manifest', 'a widget with extra properties is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('w1', 'widget', '',
      '{"properties": {"kind": "youtube", "video_id": "short"}}'))))
$$, 'P0001', 'invalid_manifest', 'a widget with a malformed video_id is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('w1', 'widget', '<iframe>',
      '{"properties": {"kind": "youtube", "video_id": "dQw4w9WgXcQ"}}'))))
$$, 'P0001', 'invalid_manifest', 'a widget with content is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('h1', 'p', 'x', '{"properties": {"hidden": "yes"}}'))))
$$, 'P0001', 'invalid_manifest', 'a non-boolean hidden flag is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('l1', 'p', 'click [here](javascript:alert(1))'))))
$$, 'P0001', 'invalid_manifest', 'a javascript: link is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('l1', 'p', 'see [img](data:text/html;base64,AAAA)'))))
$$, 'P0001', 'invalid_manifest', 'a data: link is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('l1', 'p', 'see [x](https://a.example/"onmouseover=x)'))))
$$, 'P0001', 'invalid_manifest', 'a link with a quote character is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('l1', 'p',
      '[x](https://a.example/' || repeat('a', 2000) || ')'))))
$$, 'P0001', 'invalid_manifest', 'a link longer than 2000 chars is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('c1', 'p', repeat('x', 20001)))))
$$, 'P0001', 'invalid_manifest', 'block content over 20 000 chars is rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest((SELECT jsonb_agg(public._t_block('b' || g)) FROM generate_series(1, 20001) g)))
$$, 'P0001', 'invalid_manifest', 'more than 20 000 blocks are rejected');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest((SELECT jsonb_agg(public._t_block('b' || g, 'p', repeat('x', 19000)))
                          FROM generate_series(1, 300) g)))
$$, 'P0001', 'invalid_manifest', 'a manifest over 5 MB is rejected');
SELECT is((SELECT count(*)::int FROM public.manifest_versions WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001'),
          2, 'rejected saves store nothing');

-- Everything section 2 allows, in one manifest.
SELECT lives_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(
      public._t_block('b-AbCdEf1234', 'p', '***bi*** **b** *i* [site](https://example.org/a?b=1) [mail](mailto:a@example.org) [old](http://example.org)'),
      public._t_block('0f8fad5b-d9cb-469f-a165-70867728950e', 'h1', 'Parser uuid id'),
      public._t_block('hid', 'p', 'hidden', '{"properties": {"hidden": true}}'),
      public._t_block('img', 'image', '', '{"src": "assets/p1-img_1.png", "alt": "a cat", "aspect_ratio": 1.5}'),
      public._t_block('vid', 'widget', '', '{"properties": {"kind": "youtube", "video_id": "dQw4w9WgXcQ", "title": "Intro", "hidden": false}}'),
      jsonb_build_object('id', 'new', 'type', 'p', 'content', 'editor block',
                         'bbox', jsonb_build_object('x0', 0, 'y0', 0, 'x1', 0, 'y1', 0)))))
$$, 'a manifest using links, hidden blocks, images and a YouTube widget is accepted');

-- ---------------------------------------------------------------------------
-- As user B: no access to A's book
-- ---------------------------------------------------------------------------
SELECT set_config('request.jwt.claims',
                  '{"sub":"22222222-2222-4222-8222-222222222222","role":"authenticated"}', true);
SELECT is((SELECT count(*)::int FROM public.manifest_versions WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001'),
          0, 'another user cannot read the versions');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001', 1,
    public._t_manifest(jsonb_build_array(public._t_block('p1'))))
$$, 'P0001', 'not_found', 'another user cannot save');
SELECT throws_ok($$
  SELECT * FROM public.restore_version('aaaaaaaa-0000-4000-8000-000000000001', 1, 1)
$$, 'P0001', 'not_found', 'another user cannot restore');
SELECT throws_ok($$
  INSERT INTO public.manifest_versions (book_id, version, source, asset_prefix, manifest)
  VALUES ('bbbbbbbb-0000-4000-8000-000000000001', 9, 'edit', 'p1', '{}')
$$, '42501', NULL, 'clients cannot insert versions directly, even for their own book');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('cccccccc-0000-4000-8000-000000000001', 1, '{}'::jsonb)
$$, 'P0001', 'not_found', 'saving an unknown book gives not_found');

-- ---------------------------------------------------------------------------
-- As user A: restore, new versions, pruning
-- ---------------------------------------------------------------------------
SELECT set_config('request.jwt.claims',
                  '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);
SELECT throws_ok($$ UPDATE public.manifest_versions SET manifest = '{}' WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001' $$,
                 '42501', NULL, 'owners cannot update versions directly');
SELECT throws_ok($$
  SELECT * FROM public.restore_version('aaaaaaaa-0000-4000-8000-000000000001', 1, -1)
$$, 'P0001', 'version_conflict', 'restore with a stale revision fails with version_conflict');
SELECT throws_ok($$
  SELECT * FROM public.restore_version('aaaaaaaa-0000-4000-8000-000000000001', 99,
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'))
$$, 'P0001', 'not_found', 'restoring a missing version gives not_found');
SELECT results_eq($$
  SELECT version FROM public.restore_version('aaaaaaaa-0000-4000-8000-000000000001', 1,
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'))
$$, $$ VALUES (3) $$, 'restore creates version 3');
SELECT results_eq($$
  SELECT source, base_version, asset_prefix, manifest -> 'blocks', manifest #>> '{meta,title}'
    FROM public.manifest_versions
   WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001' AND version = 3
$$, $$ SELECT 'revert'::text, 2, 'p1'::text, mv.manifest -> 'blocks', 'A renamed'::text
         FROM public.manifest_versions mv
        WHERE mv.book_id = 'aaaaaaaa-0000-4000-8000-000000000001' AND mv.version = 1 $$,
  'the revert copies version 1''s blocks and asset_prefix, base_version = 2, current books title');
SELECT is((SELECT current_version FROM public.books WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001'),
          3, 'the revert becomes current');
SELECT results_eq($$
  SELECT version FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('p1', 'p', 'after revert'))))
$$, $$ VALUES (4) $$, 'a save after a revert starts a new edit version (no coalescing into a revert)');

-- Backdate version 4 beyond the coalescing window.
RESET ROLE;
UPDATE public.manifest_versions SET updated_at = now() - interval '16 minutes'
 WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001' AND version = 4;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);
SELECT results_eq($$
  SELECT version FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('p1', 'p', 'later'))))
$$, $$ VALUES (5) $$, 'a save more than 15 minutes after the last one creates a new version');

-- Pruning: A3 has a parse version and 25 edit versions (inserted as postgres).
RESET ROLE;
INSERT INTO public.manifest_versions (book_id, version, source, base_version, asset_prefix, manifest, created_by, updated_at)
SELECT 'aaaaaaaa-0000-4000-8000-000000000003', g, CASE WHEN g = 1 THEN 'parse' ELSE 'edit' END,
       CASE WHEN g = 1 THEN NULL ELSE g - 1 END, 'p1',
       public._t_manifest(jsonb_build_array(public._t_block('p' || g))),
       CASE WHEN g = 1 THEN NULL ELSE '11111111-1111-4111-8111-111111111111'::uuid END,
       now() - interval '1 hour'
  FROM generate_series(1, 26) g;
UPDATE public.books SET current_version = 26 WHERE id = 'aaaaaaaa-0000-4000-8000-000000000003';
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);
SELECT results_eq($$
  SELECT version FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000003',
    public._t_rev('aaaaaaaa-0000-4000-8000-000000000003'),
    public._t_manifest(jsonb_build_array(public._t_block('p1'))))
$$, $$ VALUES (27) $$, 'save on a book with 25 edits creates version 27');
SELECT is((SELECT count(*)::int FROM public.manifest_versions
            WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000003' AND source IN ('edit', 'revert')),
          20, 'only the newest 20 edit/revert versions are kept');
SELECT is((SELECT min(version) FROM public.manifest_versions
            WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000003' AND source = 'edit'),
          8, 'the oldest edit versions are the ones pruned');
SELECT is((SELECT count(*)::int FROM public.manifest_versions
            WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000003' AND source = 'parse'),
          1, 'parse versions are never pruned');

-- enhancer_consent and the new pipeline columns
SELECT lives_ok($$ UPDATE public.books SET enhancer_consent = true WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001' $$,
                'owner can turn on enhancer_consent');
SELECT throws_ok($$ UPDATE public.books SET current_version = 1 WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001' $$,
                 '42501', NULL, 'owner cannot set current_version');
SELECT throws_ok($$ UPDATE public.books SET status_detail = 'hi' WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001' $$,
                 '42501', NULL, 'owner cannot set status_detail');
SELECT throws_ok($$
  INSERT INTO public.books (owner_id, title, slug, original_pdf_url, status, status_detail)
  VALUES ('11111111-1111-4111-8111-111111111111', 'x', 'mv-x-1',
          'http://127.0.0.1:54321/storage/v1/object/public/raw_pdfs/11111111-1111-4111-8111-111111111111/x_33333333-3333-4333-8333-333333333339.pdf',
          'processing', 'Done')
$$, '42501', NULL, 'owner cannot insert a book with status_detail');
SELECT is(public.request_parse('aaaaaaaa-0000-4000-8000-000000000001'), true, 'request_parse still works');
SELECT is((SELECT status_detail FROM public.books WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001'),
          'Queued', 'request_parse sets status_detail to Queued');

-- ---------------------------------------------------------------------------
-- Private bucket book_images
-- ---------------------------------------------------------------------------
RESET ROLE;
INSERT INTO storage.objects (bucket_id, name)
VALUES ('book_images', '11111111-1111-4111-8111-111111111111/aaaaaaaa-0000-4000-8000-000000000001/p1/img1.webp'),
       ('book_images', '22222222-2222-4222-8222-222222222222/bbbbbbbb-0000-4000-8000-000000000001/p1/img1.webp');
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);
SELECT results_eq($$ SELECT name FROM storage.objects WHERE bucket_id = 'book_images' $$,
                  $$ VALUES ('11111111-1111-4111-8111-111111111111/aaaaaaaa-0000-4000-8000-000000000001/p1/img1.webp'::text) $$,
                  'owner sees only the images in their own folder');
SELECT throws_ok($$
  INSERT INTO storage.objects (bucket_id, name)
  VALUES ('book_images', '11111111-1111-4111-8111-111111111111/aaaaaaaa-0000-4000-8000-000000000001/p1/evil.webp')
$$, '42501', NULL, 'owner cannot upload into book_images');
RESET ROLE;
-- Uploads stay service_role only, except custom covers (20261219000000, limited
-- to <owner>/<book>/covers/, see publishing.test.sql).
-- (Owner DELETE is allowed since 20261217000000; see book_images_and_backfill.test.sql.)
SELECT is((SELECT array_agg(policyname::text) FROM pg_policies
            WHERE schemaname = 'storage' AND tablename = 'objects' AND cmd IN ('INSERT', 'UPDATE', 'ALL')
              AND (COALESCE(qual, '') LIKE '%book_images%' OR COALESCE(with_check, '') LIKE '%book_images%')),
          ARRAY['Owners can upload custom covers'], 'the only INSERT/UPDATE policy for book_images is the custom cover upload');
SET LOCAL ROLE anon;
SELECT set_config('request.jwt.claims', '{"role":"anon"}', true);
SELECT is((SELECT count(*)::int FROM storage.objects WHERE bucket_id = 'book_images'),
          0, 'anon sees no book_images objects');

-- ---------------------------------------------------------------------------
-- As anon
-- ---------------------------------------------------------------------------
SELECT throws_ok($$ SELECT * FROM public.manifest_versions $$, '42501', NULL, 'anon cannot read manifest_versions');
SELECT throws_ok($$ SELECT * FROM public.books $$, '42501', NULL, 'anon cannot read the books table');
SELECT results_eq($$ SELECT id, slug, title FROM public.published_books ORDER BY id $$,
                  $$ VALUES ('bbbbbbbb-0000-4000-8000-000000000001'::uuid, 'mv-b-one'::text, 'B one'::text) $$,
                  'anon reads published books through published_books');
SELECT throws_ok($$ SELECT book_id FROM public.codex_manifests $$, '42501', NULL,
                 'anon cannot read live manifests, even of published books (phase 3)');
SELECT throws_ok($$ SELECT * FROM public.save_manifest('aaaaaaaa-0000-4000-8000-000000000001', 1, '{}'::jsonb) $$,
                 '42501', NULL, 'anon cannot execute save_manifest');

-- ---------------------------------------------------------------------------
-- Deleting a book removes its versions
-- ---------------------------------------------------------------------------
RESET ROLE;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);
DELETE FROM public.books WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001';
RESET ROLE;
SELECT is((SELECT count(*)::int FROM public.manifest_versions WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001'),
          0, 'deleting a book cascades to its versions');

SELECT * FROM finish();
ROLLBACK;
