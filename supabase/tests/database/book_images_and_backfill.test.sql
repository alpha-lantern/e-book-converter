-- pgTAP tests for supabase/migrations/20261217000000_book_images_delete_and_backfill_fn.sql:
-- owner DELETE on book_images, and private.backfill_manifest_versions() on real rows.
-- Run locally with: supabase test db
-- Everything runs in one transaction and is rolled back.

BEGIN;
CREATE EXTENSION IF NOT EXISTS pgtap WITH SCHEMA extensions;

SELECT plan(21);

-- ---------------------------------------------------------------------------
-- Fixtures (as postgres)
-- ---------------------------------------------------------------------------
INSERT INTO auth.users (id, email, aud, role)
VALUES ('11111111-1111-4111-8111-111111111111', 'a@example.test', 'authenticated', 'authenticated'),
       ('22222222-2222-4222-8222-222222222222', 'b@example.test', 'authenticated', 'authenticated');

-- Pre-migration shape: books + codex_manifests, no manifest_versions.
--   X: A's book, images are its own public book_assets URLs (two hosts) -> rewritten
--   Y: A's book, one image points into another book's folder -> left as is, flagged
--   Z: B's book that already has a version -> skipped
--   W: B's book whose manifest has no blocks array -> backfilled unchanged
INSERT INTO public.books (id, owner_id, title, slug, status)
VALUES ('aaaaaaaa-0000-4000-8000-0000000000a1', '11111111-1111-4111-8111-111111111111', 'X', 'bf-x', 'completed'),
       ('aaaaaaaa-0000-4000-8000-0000000000a2', '11111111-1111-4111-8111-111111111111', 'Y', 'bf-y', 'completed'),
       ('bbbbbbbb-0000-4000-8000-0000000000b1', '22222222-2222-4222-8222-222222222222', 'Z', 'bf-z', 'completed'),
       ('bbbbbbbb-0000-4000-8000-0000000000b2', '22222222-2222-4222-8222-222222222222', 'W', 'bf-w', 'completed');

INSERT INTO public.codex_manifests (book_id, manifest_data, parser_version, last_updated)
VALUES
  ('aaaaaaaa-0000-4000-8000-0000000000a1', jsonb_build_object(
     'meta', jsonb_build_object('title', 'X', 'author', 'A', 'base_size', 12),
     'blocks', jsonb_build_array(
        jsonb_build_object('id', 'p1', 'type', 'p', 'content', 'text'),
        jsonb_build_object('id', 'i1', 'type', 'image', 'content', '', 'src',
          'http://127.0.0.1:54321/storage/v1/object/public/book_assets/11111111-1111-4111-8111-111111111111/aaaaaaaa-0000-4000-8000-0000000000a1/assets/p1-img1.webp'),
        jsonb_build_object('id', 'i2', 'type', 'image', 'content', '', 'src',
          'https://proj.supabase.co/storage/v1/object/public/book_assets/11111111-1111-4111-8111-111111111111/aaaaaaaa-0000-4000-8000-0000000000a1/assets/b_2.webp'))),
   '0.1.0', '2026-01-02 03:04:05+00'),
  ('aaaaaaaa-0000-4000-8000-0000000000a2', jsonb_build_object(
     'meta', jsonb_build_object('title', 'Y', 'author', 'A', 'base_size', 12),
     'blocks', jsonb_build_array(
        jsonb_build_object('id', 'i1', 'type', 'image', 'content', '', 'src',
          'http://127.0.0.1:54321/storage/v1/object/public/book_assets/11111111-1111-4111-8111-111111111111/aaaaaaaa-0000-4000-8000-0000000000a2/assets/ok.webp'),
        jsonb_build_object('id', 'i2', 'type', 'image', 'content', '', 'src',
          'http://127.0.0.1:54321/storage/v1/object/public/book_assets/22222222-2222-4222-8222-222222222222/bbbbbbbb-0000-4000-8000-0000000000b1/assets/foreign.webp'))),
   '0.1.0', '2026-01-02 03:04:05+00'),
  ('bbbbbbbb-0000-4000-8000-0000000000b1', '{"meta": {"title": "Z", "author": "B", "base_size": 12}, "blocks": [], "marker": "already"}',
   '0.1.0', '2026-01-02 03:04:05+00'),
  ('bbbbbbbb-0000-4000-8000-0000000000b2', '{"meta": {"title": "W"}, "pages": []}',
   NULL, NULL);

INSERT INTO public.manifest_versions (book_id, version, source, asset_prefix, manifest)
VALUES ('bbbbbbbb-0000-4000-8000-0000000000b1', 1, 'parse', 'p1', '{"meta": {"title": "Z"}, "marker": "version"}');
UPDATE public.books SET current_version = 1 WHERE id = 'bbbbbbbb-0000-4000-8000-0000000000b1';

-- ---------------------------------------------------------------------------
-- Backfill
-- ---------------------------------------------------------------------------
SELECT ok(NOT has_function_privilege('authenticated', 'private.backfill_manifest_versions()', 'EXECUTE')
          AND NOT has_function_privilege('anon', 'private.backfill_manifest_versions()', 'EXECUTE')
          AND NOT has_function_privilege('service_role', 'private.backfill_manifest_versions()', 'EXECUTE'),
          'clients cannot execute the backfill');
SELECT ok(NOT has_schema_privilege('authenticated', 'private', 'USAGE')
          AND NOT has_schema_privilege('anon', 'private', 'USAGE'),
          'clients have no USAGE on schema private');

SELECT results_eq($$ SELECT book_id, unmatched_srcs FROM private.backfill_manifest_versions() ORDER BY book_id $$,
                  $$ VALUES ('aaaaaaaa-0000-4000-8000-0000000000a1'::uuid, false),
                            ('aaaaaaaa-0000-4000-8000-0000000000a2'::uuid, true),
                            ('bbbbbbbb-0000-4000-8000-0000000000b2'::uuid, false) $$,
                  'backfill returns the books it versioned and flags unmatched srcs (Z skipped)');

SELECT results_eq($$ SELECT version, source, asset_prefix, base_version, created_by, parser_version, created_at
                       FROM public.manifest_versions WHERE book_id = 'aaaaaaaa-0000-4000-8000-0000000000a1' $$,
                  $$ VALUES (1, 'parse'::text, 'p1'::text, NULL::int, NULL::uuid, '0.1.0'::text,
                             '2026-01-02 03:04:05+00'::timestamptz) $$,
                  'X: version 1 is a parse version in p1, dated from last_updated');
SELECT results_eq($$ SELECT e.b ->> 'src' FROM public.manifest_versions mv,
                            jsonb_array_elements(mv.manifest -> 'blocks') WITH ORDINALITY AS e(b, o)
                      WHERE mv.book_id = 'aaaaaaaa-0000-4000-8000-0000000000a1' ORDER BY e.o $$,
                  $$ VALUES (NULL::text), ('assets/p1-img1.webp'), ('assets/b_2.webp') $$,
                  'X: own book_assets URLs (any host) are rewritten to assets/<name>');
SELECT is((SELECT manifest_data FROM public.codex_manifests WHERE book_id = 'aaaaaaaa-0000-4000-8000-0000000000a1'),
          (SELECT manifest FROM public.manifest_versions WHERE book_id = 'aaaaaaaa-0000-4000-8000-0000000000a1'),
          'X: codex_manifests holds the rewritten copy');
SELECT is((SELECT current_version FROM public.books WHERE id = 'aaaaaaaa-0000-4000-8000-0000000000a1'),
          1, 'X: current_version = 1');

SELECT results_eq($$ SELECT e.b ->> 'src' FROM public.manifest_versions mv,
                            jsonb_array_elements(mv.manifest -> 'blocks') WITH ORDINALITY AS e(b, o)
                      WHERE mv.book_id = 'aaaaaaaa-0000-4000-8000-0000000000a2' ORDER BY e.o $$,
                  $$ VALUES ('assets/ok.webp'::text),
                            ('http://127.0.0.1:54321/storage/v1/object/public/book_assets/22222222-2222-4222-8222-222222222222/bbbbbbbb-0000-4000-8000-0000000000b1/assets/foreign.webp') $$,
                  'Y: own URL rewritten, another book''s URL left untouched');
SELECT is((SELECT current_version FROM public.books WHERE id = 'aaaaaaaa-0000-4000-8000-0000000000a2'),
          1, 'Y: still gets version 1 (the editor reports the src on save)');

SELECT results_eq($$ SELECT count(*)::int, min(manifest ->> 'marker') FROM public.manifest_versions
                      WHERE book_id = 'bbbbbbbb-0000-4000-8000-0000000000b1' $$,
                  $$ VALUES (1, 'version'::text) $$,
                  'Z: an already versioned book is skipped (its version is untouched)');
SELECT is((SELECT manifest_data ->> 'marker' FROM public.codex_manifests WHERE book_id = 'bbbbbbbb-0000-4000-8000-0000000000b1'),
          'already', 'Z: its codex_manifests row is untouched');

SELECT results_eq($$ SELECT manifest, created_at <= now() FROM public.manifest_versions
                      WHERE book_id = 'bbbbbbbb-0000-4000-8000-0000000000b2' $$,
                  $$ VALUES ('{"meta": {"title": "W"}, "pages": []}'::jsonb, true) $$,
                  'W: a manifest without a blocks array is versioned unchanged (NULL last_updated -> now)');

-- Idempotency
SELECT is((SELECT count(*)::int FROM private.backfill_manifest_versions()), 0,
          'a second backfill run versions nothing');
SELECT is((SELECT count(*)::int FROM public.manifest_versions
            WHERE book_id IN ('aaaaaaaa-0000-4000-8000-0000000000a1', 'aaaaaaaa-0000-4000-8000-0000000000a2',
                              'bbbbbbbb-0000-4000-8000-0000000000b1', 'bbbbbbbb-0000-4000-8000-0000000000b2')),
          4, 'still exactly one version per book after the second run');

-- ---------------------------------------------------------------------------
-- book_images: owner delete
-- ---------------------------------------------------------------------------
INSERT INTO storage.objects (bucket_id, name)
VALUES ('book_images', '11111111-1111-4111-8111-111111111111/aaaaaaaa-0000-4000-8000-0000000000a1/p1/a.webp'),
       ('book_images', '11111111-1111-4111-8111-111111111111/aaaaaaaa-0000-4000-8000-0000000000a1/p1/b.webp'),
       ('book_images', '22222222-2222-4222-8222-222222222222/bbbbbbbb-0000-4000-8000-0000000000b1/p1/c.webp');

SELECT ok(EXISTS (SELECT 1 FROM pg_policies
                   WHERE schemaname = 'storage' AND tablename = 'objects'
                     AND policyname = 'Owners can delete their book images'
                     AND cmd = 'DELETE' AND roles = '{authenticated}'),
          'owner DELETE policy exists for authenticated only');

-- Storage's protect_objects_delete trigger refuses plain SQL deletes; the
-- Storage API sets storage.allow_delete_query = 'true' for its own deletes
-- and RLS then decides. The tests below do the same to mirror the API path.
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);
SELECT throws_ok($$ DELETE FROM storage.objects WHERE bucket_id = 'book_images' $$,
                 '42501', 'Direct deletion from storage tables is not allowed. Use the Storage API instead.',
                 'plain SQL deletes are refused (the editor must use the Storage API)');
RESET ROLE;
SELECT set_config('storage.allow_delete_query', 'true', true);

-- anon: deletes nothing (no policy; may also lack the privilege).
SET LOCAL ROLE anon;
SELECT set_config('request.jwt.claims', '{"role":"anon"}', true);
WITH d AS (DELETE FROM storage.objects WHERE bucket_id = 'book_images' RETURNING 1)
SELECT is(count(*)::int, 0, 'anon deletes no book_images objects') FROM d;

-- A deletes one own object, and tries B's.
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);
WITH d AS (DELETE FROM storage.objects
                       WHERE bucket_id = 'book_images'
                         AND name = '22222222-2222-4222-8222-222222222222/bbbbbbbb-0000-4000-8000-0000000000b1/p1/c.webp'
                      RETURNING 1)
SELECT is(count(*)::int, 0, 'owner cannot delete another user''s object') FROM d;
WITH d AS (DELETE FROM storage.objects
                       WHERE bucket_id = 'book_images'
                         AND name LIKE '11111111-1111-4111-8111-111111111111/aaaaaaaa-0000-4000-8000-0000000000a1/%'
                      RETURNING 1)
SELECT is(count(*)::int, 2, 'owner deletes the objects of their own book folder') FROM d;
SELECT throws_ok($$
  INSERT INTO storage.objects (bucket_id, name)
  VALUES ('book_images', '11111111-1111-4111-8111-111111111111/aaaaaaaa-0000-4000-8000-0000000000a1/p1/new.webp')
$$, '42501', NULL, 'owner still cannot upload into book_images');

RESET ROLE;
SELECT results_eq($$ SELECT name FROM storage.objects WHERE bucket_id = 'book_images' ORDER BY name $$,
                  $$ VALUES ('22222222-2222-4222-8222-222222222222/bbbbbbbb-0000-4000-8000-0000000000b1/p1/c.webp'::text) $$,
                  'only B''s object remains');

SELECT * FROM finish();
ROLLBACK;
