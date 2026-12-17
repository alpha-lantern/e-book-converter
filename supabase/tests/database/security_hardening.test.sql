-- pgTAP tests for supabase/migrations/20261215000000_security_hardening.sql
-- Run locally with: supabase test db
-- Everything runs in one transaction and is rolled back.

BEGIN;
CREATE EXTENSION IF NOT EXISTS pgtap WITH SCHEMA extensions;

SELECT plan(63);

-- ---------------------------------------------------------------------------
-- Fixtures (as postgres, i.e. a trusted writer)
-- ---------------------------------------------------------------------------
-- User A: 11111111-..., user B: 22222222-...
INSERT INTO auth.users (id, email, aud, role)
VALUES ('11111111-1111-4111-8111-111111111111', 'a@example.test', 'authenticated', 'authenticated'),
       ('22222222-2222-4222-8222-222222222222', 'b@example.test', 'authenticated', 'authenticated');
-- profiles rows are created by the on_auth_user_created trigger.

INSERT INTO public.books (id, owner_id, title, slug, original_pdf_url, status, error_log, is_published)
VALUES
  -- A1: A's parsed (then failed) book with a manifest
  ('aaaaaaaa-0000-4000-8000-000000000001', '11111111-1111-4111-8111-111111111111', 'A one', 'a-one',
   'http://127.0.0.1:54321/storage/v1/object/public/raw_pdfs/11111111-1111-4111-8111-111111111111/a-one_33333333-3333-4333-8333-333333333331.pdf',
   'failed', 'old error', false),
  -- A3: A's second book (cooldown / cap tests)
  ('aaaaaaaa-0000-4000-8000-000000000003', '11111111-1111-4111-8111-111111111111', 'A three', 'a-three',
   'http://127.0.0.1:54321/storage/v1/object/public/raw_pdfs/11111111-1111-4111-8111-111111111111/a-three_33333333-3333-4333-8333-333333333333.pdf',
   'completed', NULL, false),
  -- A4: A's third book
  ('aaaaaaaa-0000-4000-8000-000000000004', '11111111-1111-4111-8111-111111111111', 'A four', 'a-four',
   'http://127.0.0.1:54321/storage/v1/object/public/raw_pdfs/11111111-1111-4111-8111-111111111111/a-four_33333333-3333-4333-8333-333333333334.pdf',
   'completed', NULL, false),
  -- B1: B's published book, B2: B's unpublished book
  ('bbbbbbbb-0000-4000-8000-000000000001', '22222222-2222-4222-8222-222222222222', 'B one', 'b-one',
   'http://127.0.0.1:54321/storage/v1/object/public/raw_pdfs/22222222-2222-4222-8222-222222222222/b-one_44444444-4444-4444-8444-444444444441.pdf',
   'completed', NULL, false),
  ('bbbbbbbb-0000-4000-8000-000000000002', '22222222-2222-4222-8222-222222222222', 'B two', 'b-two',
   'http://127.0.0.1:54321/storage/v1/object/public/raw_pdfs/22222222-2222-4222-8222-222222222222/b-two_44444444-4444-4444-8444-444444444442.pdf',
   'completed', NULL, false);

INSERT INTO public.codex_manifests (book_id, manifest_data)
VALUES ('aaaaaaaa-0000-4000-8000-000000000001', '{"meta": {"title": "A one"}, "pages": []}'),
       ('bbbbbbbb-0000-4000-8000-000000000001', '{"meta": {"title": "B one"}, "pages": []}'),
       ('bbbbbbbb-0000-4000-8000-000000000002', '{"meta": {"title": "B two"}, "pages": []}');

-- B1 is published (phase 3: a published book always has its publication).
INSERT INTO public.publications (id, book_id, version, manifest)
VALUES ('b0000000-0000-4000-8000-000000000001', 'bbbbbbbb-0000-4000-8000-000000000001', 1, '{"meta": {"title": "B one"}}');
UPDATE public.books SET is_published = true, current_publication = 'b0000000-0000-4000-8000-000000000001'
 WHERE id = 'bbbbbbbb-0000-4000-8000-000000000001';

-- ---------------------------------------------------------------------------
-- Static checks: grants, bucket limits
-- ---------------------------------------------------------------------------
SELECT ok(NOT has_function_privilege('anon', 'public.request_parse(uuid)', 'EXECUTE'),
          'anon cannot execute request_parse');
SELECT ok(has_function_privilege('authenticated', 'public.request_parse(uuid)', 'EXECUTE'),
          'authenticated can execute request_parse');
SELECT ok(NOT has_column_privilege('authenticated', 'public.books', 'status', 'UPDATE'),
          'authenticated has no UPDATE privilege on books.status');
SELECT ok(has_column_privilege('authenticated', 'public.books', 'seo_title', 'UPDATE'),
          'authenticated has UPDATE privilege on books.seo_title');
SELECT ok(NOT has_table_privilege('authenticated', 'public.parse_requests', 'SELECT'),
          'authenticated cannot read parse_requests');
SELECT is((SELECT file_size_limit FROM storage.buckets WHERE id = 'raw_pdfs'), 52428800::bigint,
          'raw_pdfs has a 50 MiB file size limit');
SELECT is((SELECT allowed_mime_types FROM storage.buckets WHERE id = 'raw_pdfs'), ARRAY['application/pdf'],
          'raw_pdfs only accepts application/pdf');
SELECT is((SELECT file_size_limit FROM storage.buckets WHERE id = 'book_assets'), 10485760::bigint,
          'book_assets has a 10 MiB file size limit');
SELECT ok(NOT EXISTS (SELECT 1 FROM storage.buckets WHERE id = 'book_assets' AND 'image/svg+xml' = ANY (allowed_mime_types)),
          'book_assets does not accept SVG');

-- ---------------------------------------------------------------------------
-- As user A
-- ---------------------------------------------------------------------------
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);

-- books INSERT ---------------------------------------------------------------
SELECT lives_ok($$
  INSERT INTO public.books (id, owner_id, title, slug, original_pdf_url, status)
  VALUES ('aaaaaaaa-0000-4000-8000-000000000002', '11111111-1111-4111-8111-111111111111',
          'My Book', 'my-book-1765000000000',
          'http://127.0.0.1:54321/storage/v1/object/public/raw_pdfs/11111111-1111-4111-8111-111111111111/my-book_33333333-3333-4333-8333-333333333332.pdf',
          'processing')
$$, 'owner can insert a valid book (same shape as the editor)');

SELECT throws_ok($$
  INSERT INTO public.books (owner_id, title, slug, original_pdf_url, status)
  VALUES ('11111111-1111-4111-8111-111111111111', 'x', 'x-1',
          'http://127.0.0.1:54321/storage/v1/object/public/raw_pdfs/11111111-1111-4111-8111-111111111111/x_33333333-3333-4333-8333-333333333339.pdf',
          'completed')
$$, '42501', NULL, 'cannot insert a book with status completed');

SELECT throws_ok($$
  INSERT INTO public.books (owner_id, title, slug, original_pdf_url, status, error_log)
  VALUES ('11111111-1111-4111-8111-111111111111', 'x', 'x-2',
          'http://127.0.0.1:54321/storage/v1/object/public/raw_pdfs/11111111-1111-4111-8111-111111111111/x_33333333-3333-4333-8333-333333333339.pdf',
          'processing', 'boom')
$$, '42501', NULL, 'cannot insert a book with an error_log');

SELECT throws_ok($$
  INSERT INTO public.books (owner_id, title, slug, original_pdf_url, status)
  VALUES ('11111111-1111-4111-8111-111111111111', 'x', 'x-3',
          'http://127.0.0.1:54321/storage/v1/object/public/raw_pdfs/22222222-2222-4222-8222-222222222222/b-one_44444444-4444-4444-8444-444444444441.pdf',
          'processing')
$$, '42501', NULL, 'cannot insert a book pointing into someone else''s raw_pdfs folder');

SELECT throws_ok($$
  INSERT INTO public.books (owner_id, title, slug, original_pdf_url, status)
  VALUES ('11111111-1111-4111-8111-111111111111', 'x', 'x-4',
          'http://127.0.0.1:54321/storage/v1/object/public/book_assets/11111111-1111-4111-8111-111111111111/x_33333333-3333-4333-8333-333333333339.pdf',
          'processing')
$$, '42501', NULL, 'cannot insert a book pointing outside raw_pdfs');

SELECT throws_ok($$
  INSERT INTO public.books (owner_id, title, slug, original_pdf_url, status)
  VALUES ('22222222-2222-4222-8222-222222222222', 'x', 'x-5',
          'http://127.0.0.1:54321/storage/v1/object/public/raw_pdfs/22222222-2222-4222-8222-222222222222/x_44444444-4444-4444-8444-444444444449.pdf',
          'processing')
$$, '42501', NULL, 'cannot insert a book owned by someone else');

SELECT throws_ok($$
  INSERT INTO public.books (owner_id, title, slug, original_pdf_url, status, is_published)
  VALUES ('11111111-1111-4111-8111-111111111111', 'x', 'x-6',
          'http://127.0.0.1:54321/storage/v1/object/public/raw_pdfs/11111111-1111-4111-8111-111111111111/x_33333333-3333-4333-8333-333333333339.pdf',
          'processing', true)
$$, '42501', NULL, 'cannot insert an already published book');

-- books UPDATE ---------------------------------------------------------------
SELECT lives_ok($$
  UPDATE public.books
     SET title = 'A one (edited)', description = 'desc', author = 'Ann',
         seo_title = 'SEO', seo_description = 'SEO desc', seo_tags = ARRAY['x','y']
   WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001'
$$, 'owner can update editorial columns (is_published is server-only since phase 3)');

SELECT is((SELECT manifest_data->'meta'->>'title' FROM public.codex_manifests
            WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001'),
          'A one (edited)',
          'hybrid-sync trigger still copies editorial fields into the manifest');

SELECT throws_ok($$ UPDATE public.books SET status = 'completed' WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001' $$,
                 '42501', NULL, 'cannot update status');
SELECT throws_ok($$ UPDATE public.books SET error_log = NULL WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001' $$,
                 '42501', NULL, 'cannot update error_log');
SELECT throws_ok($$ UPDATE public.books SET original_pdf_url = 'http://evil.test/x.pdf' WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001' $$,
                 '42501', NULL, 'cannot update original_pdf_url');
SELECT throws_ok($$ UPDATE public.books SET owner_id = '22222222-2222-4222-8222-222222222222' WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001' $$,
                 '42501', NULL, 'cannot update owner_id');
SELECT throws_ok($$ UPDATE public.books SET slug = 'b-one' WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001' $$,
                 'P0001', 'slug_taken', 'cannot take another book''s slug (slugs are editable since phase 3)');
SELECT throws_ok($$ UPDATE public.books SET created_at = now() - interval '1 year' WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001' $$,
                 '42501', NULL, 'cannot update created_at');

-- Cross-tenant update silently matches no rows (checked below as postgres).
UPDATE public.books SET title = 'hacked' WHERE id = 'bbbbbbbb-0000-4000-8000-000000000001';

-- codex_manifests ------------------------------------------------------------
SELECT throws_ok($$
  INSERT INTO public.codex_manifests (book_id, manifest_data)
  VALUES ('aaaaaaaa-0000-4000-8000-000000000002', '{"meta": {}}')
$$, '42501', NULL, 'owner cannot insert a manifest');
SELECT throws_ok($$
  UPDATE public.codex_manifests SET manifest_data = '{"evil": true}'
   WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001'
$$, '42501', NULL, 'owner cannot update a manifest');
SELECT throws_ok($$
  DELETE FROM public.codex_manifests WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001'
$$, '42501', NULL, 'owner cannot delete a manifest');
SELECT is((SELECT count(*)::int FROM public.codex_manifests
            WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001'), 1,
          'owner can still read their own manifest');
SELECT is((SELECT count(*)::int FROM public.codex_manifests
            WHERE book_id = 'bbbbbbbb-0000-4000-8000-000000000002'), 0,
          'owner cannot read another user''s unpublished manifest');

-- widgets --------------------------------------------------------------------
SELECT lives_ok($$
  INSERT INTO public.widgets (book_id, block_id, type, config)
  VALUES ('aaaaaaaa-0000-4000-8000-000000000001', 'b1', 'youtube', '{"video_id": "abc"}')
$$, 'owner can add a widget to their own book');
SELECT throws_ok($$
  INSERT INTO public.widgets (book_id, block_id, type, config)
  VALUES ('bbbbbbbb-0000-4000-8000-000000000001', 'b1', 'youtube', '{"video_id": "abc"}')
$$, '42501', NULL, 'cannot add a widget to another user''s book');

-- parse_requests / request_parse --------------------------------------------
SELECT throws_ok($$ SELECT * FROM public.parse_requests $$,
                 '42501', NULL, 'authenticated cannot read parse_requests directly');

SELECT is(public.request_parse('aaaaaaaa-0000-4000-8000-000000000001'), true,
          'request_parse succeeds for an owned book');
SELECT results_eq($$ SELECT status::text, error_log FROM public.books
                      WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001' $$,
                  $$ VALUES ('processing'::text, NULL::text) $$,
                  'request_parse requeues the book (status processing, error_log cleared)');
SELECT throws_ok($$ SELECT public.request_parse('aaaaaaaa-0000-4000-8000-000000000001') $$,
                 'PT429', NULL, 'second request within the cooldown is rate limited');
SELECT throws_ok($$ SELECT public.request_parse('bbbbbbbb-0000-4000-8000-000000000001') $$,
                 'PT404', NULL, 'request_parse rejects another user''s (published) book');
SELECT throws_ok($$ SELECT public.request_parse('cccccccc-0000-4000-8000-000000000001') $$,
                 'PT404', NULL, 'request_parse rejects an unknown book');

-- ---------------------------------------------------------------------------
-- As postgres: cooldown expiry and daily cap
-- ---------------------------------------------------------------------------
RESET ROLE;

SELECT is((SELECT title FROM public.books WHERE id = 'bbbbbbbb-0000-4000-8000-000000000001'), 'B one',
          'cross-tenant update changed nothing');

-- A3 was requested 3 minutes ago: cooldown is over.
INSERT INTO public.parse_requests (user_id, book_id, requested_at)
VALUES ('11111111-1111-4111-8111-111111111111', 'aaaaaaaa-0000-4000-8000-000000000003', now() - interval '3 minutes');

SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);
SELECT is(public.request_parse('aaaaaaaa-0000-4000-8000-000000000003'), true,
          'request_parse is allowed again after the cooldown');
RESET ROLE;

-- A now has 3 requests in the window; add 17 more (one old, outside the window,
-- does not count) to reach the cap of 20.
INSERT INTO public.parse_requests (user_id, book_id, requested_at)
SELECT '11111111-1111-4111-8111-111111111111', NULL, now() - interval '1 hour'
  FROM generate_series(1, 17);
INSERT INTO public.parse_requests (user_id, book_id, requested_at)
VALUES ('11111111-1111-4111-8111-111111111111', NULL, now() - interval '25 hours');

SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);
SELECT throws_ok($$ SELECT public.request_parse('aaaaaaaa-0000-4000-8000-000000000004') $$,
                 'PT429', NULL, 'request_parse enforces the per-user daily cap');

-- B is unaffected by A's cap.
SELECT set_config('request.jwt.claims',
                  '{"sub":"22222222-2222-4222-8222-222222222222","role":"authenticated"}', true);
SELECT is(public.request_parse('bbbbbbbb-0000-4000-8000-000000000002'), true,
          'the daily cap is per user');

-- ---------------------------------------------------------------------------
-- As anon
-- ---------------------------------------------------------------------------
RESET ROLE;
SET LOCAL ROLE anon;
SELECT set_config('request.jwt.claims', '{"role":"anon"}', true);

SELECT throws_ok($$ SELECT book_id FROM public.codex_manifests $$, '42501', NULL,
                 'anon cannot read live manifests, even of published books (phase 3)');
SELECT throws_ok($$ SELECT public.request_parse('bbbbbbbb-0000-4000-8000-000000000001') $$,
                 '42501', NULL, 'anon cannot execute request_parse');
SELECT throws_ok($$
  INSERT INTO public.books (owner_id, title, slug, original_pdf_url, status)
  VALUES ('11111111-1111-4111-8111-111111111111', 'x', 'x-7', 'http://x/y.pdf', 'processing')
$$, '42501', NULL, 'anon cannot insert books');
SELECT throws_ok($$ UPDATE public.codex_manifests SET manifest_data = '{}' $$,
                 '42501', NULL, 'anon cannot write manifests');

-- ---------------------------------------------------------------------------
-- service_role (parser) can still write pipeline columns and manifests
-- ---------------------------------------------------------------------------
RESET ROLE;
SET LOCAL ROLE service_role;
SELECT lives_ok($$
  UPDATE public.books SET status = 'completed', error_log = NULL
   WHERE id = 'aaaaaaaa-0000-4000-8000-000000000002'
$$, 'service_role can update status/error_log');
SELECT lives_ok($$
  INSERT INTO public.codex_manifests (book_id, manifest_data)
  VALUES ('aaaaaaaa-0000-4000-8000-000000000002', '{"meta": {}}')
  ON CONFLICT (book_id) DO UPDATE SET manifest_data = EXCLUDED.manifest_data
$$, 'service_role can upsert manifests');

SELECT lives_ok($$ UPDATE public.profiles SET plan_level = 'pro'
                     WHERE id = '22222222-2222-4222-8222-222222222222' $$,
                'service_role can change plan_level');

-- ---------------------------------------------------------------------------
-- profiles
-- ---------------------------------------------------------------------------
-- Sign-up: the SECURITY DEFINER handle_new_user trigger on auth.users must
-- still create the profile. (GoTrue inserts as supabase_auth_admin; postgres
-- cannot SET ROLE to it here, so the insert runs as postgres.)
RESET ROLE;
INSERT INTO auth.users (id, email, aud, role, raw_user_meta_data)
VALUES ('55555555-5555-4555-8555-555555555555', 'c@example.test', 'authenticated', 'authenticated',
        '{"full_name": "Carol", "organization_name": "Org C"}');
SELECT results_eq($$ SELECT full_name, organization_name, plan_level FROM public.profiles
                      WHERE id = '55555555-5555-4555-8555-555555555555' $$,
                  $$ VALUES ('Carol'::text, 'Org C'::text, 'free'::text) $$,
                  'sign-up trigger creates the profile from user metadata');

SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);
SELECT lives_ok($$ UPDATE public.profiles
                      SET full_name = 'Ann A', organization_name = 'Ann Org', avatar_url = 'https://example.test/a.png'
                    WHERE id = '11111111-1111-4111-8111-111111111111' $$,
                'owner can update full_name, organization_name, avatar_url');
SELECT is((SELECT full_name FROM public.profiles WHERE id = '11111111-1111-4111-8111-111111111111'),
          'Ann A', 'owner reads the updated profile');
SELECT is((SELECT count(*)::int FROM public.profiles), 1, 'owner sees only their own profile');
SELECT throws_ok($$ UPDATE public.profiles SET plan_level = 'enterprise'
                     WHERE id = '11111111-1111-4111-8111-111111111111' $$,
                 '42501', NULL, 'owner cannot change their own plan_level');
SELECT throws_ok($$ UPDATE public.profiles SET id = '66666666-6666-4666-8666-666666666666'
                     WHERE id = '11111111-1111-4111-8111-111111111111' $$,
                 '42501', NULL, 'owner cannot change their profile id');
SELECT throws_ok($$ INSERT INTO public.profiles (id, plan_level)
                    VALUES ('11111111-1111-4111-8111-111111111111', 'enterprise') $$,
                 '42501', NULL, 'clients cannot insert profiles');
SELECT throws_ok($$ DELETE FROM public.profiles WHERE id = '11111111-1111-4111-8111-111111111111' $$,
                 '42501', NULL, 'clients cannot delete profiles');
-- Cross-tenant update matches no rows (checked below as postgres).
UPDATE public.profiles SET full_name = 'hacked' WHERE id = '22222222-2222-4222-8222-222222222222';

RESET ROLE;
SELECT is((SELECT full_name FROM public.profiles WHERE id = '22222222-2222-4222-8222-222222222222'),
          '', 'cross-tenant profile update changed nothing');
SET LOCAL ROLE anon;
SELECT throws_ok($$ SELECT * FROM public.profiles $$, '42501', NULL, 'anon cannot read profiles');

-- ---------------------------------------------------------------------------
-- Defence in depth: the update guard trigger blocks protected columns even
-- if column privileges are widened again (grant is rolled back with the test).
-- ---------------------------------------------------------------------------
RESET ROLE;
GRANT UPDATE ON public.books TO authenticated;
GRANT UPDATE ON public.profiles TO authenticated;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"11111111-1111-4111-8111-111111111111","role":"authenticated"}', true);
SELECT throws_ok($$ UPDATE public.profiles SET plan_level = 'enterprise'
                     WHERE id = '11111111-1111-4111-8111-111111111111' $$,
                 '42501', 'profiles: only full_name, organization_name and avatar_url can be updated',
                 'profiles guard trigger rejects plan_level changes even with a table-wide UPDATE grant');
SELECT throws_ok($$ UPDATE public.books SET status = 'completed' WHERE id = 'aaaaaaaa-0000-4000-8000-000000000003' $$,
                 '42501', 'books: only editorial columns can be updated',
                 'guard trigger rejects status changes even with a table-wide UPDATE grant');

-- ---------------------------------------------------------------------------
-- Owner delete cascades to manifest and widgets; rate-limit history survives
-- ---------------------------------------------------------------------------
SELECT lives_ok($$ DELETE FROM public.books WHERE id = 'aaaaaaaa-0000-4000-8000-000000000001' $$,
                'owner can delete their own book');
RESET ROLE;
SELECT is((SELECT count(*)::int FROM public.codex_manifests WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001')
          + (SELECT count(*)::int FROM public.widgets WHERE book_id = 'aaaaaaaa-0000-4000-8000-000000000001'),
          0, 'deleting a book cascades to its manifest and widgets');
SELECT is((SELECT count(*)::int FROM public.parse_requests
            WHERE user_id = '11111111-1111-4111-8111-111111111111'
              AND requested_at > now() - interval '24 hours'),
          20, 'deleting a book does not reset the user''s daily parse count');

SELECT * FROM finish();
ROLLBACK;
