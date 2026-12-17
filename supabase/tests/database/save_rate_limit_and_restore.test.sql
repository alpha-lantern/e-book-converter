-- pgTAP tests for supabase/migrations/20261218000000_save_rate_limit_and_restore_validation.sql:
-- the save_manifest rate limit, restore_version re-validation, and
-- record_parse_version on a book that no longer exists.
-- Run locally with: supabase test db
-- Everything runs in one transaction and is rolled back (now() is fixed, so
-- every save below falls in the same rate-limit window unless it is backdated).

BEGIN;
CREATE EXTENSION IF NOT EXISTS pgtap WITH SCHEMA extensions;

SELECT plan(21);

-- ---------------------------------------------------------------------------
-- Fixtures (as postgres)
-- ---------------------------------------------------------------------------
-- User C: 33333333-..., user D: 44444444-...
INSERT INTO auth.users (id, email, aud, role)
VALUES ('33333333-3333-4333-8333-333333333333', 'c@example.test', 'authenticated', 'authenticated'),
       ('44444444-4444-4444-8444-444444444444', 'd@example.test', 'authenticated', 'authenticated');

INSERT INTO public.books (id, owner_id, title, slug, status)
VALUES ('cccccccc-0000-4000-8000-000000000001', '33333333-3333-4333-8333-333333333333', 'C one', 'rl-c-one', 'processing'),
       ('cccccccc-0000-4000-8000-000000000003', '33333333-3333-4333-8333-333333333333', 'C three', 'rl-c-three', 'processing');

CREATE FUNCTION public._t_block(p_id text, p_type text DEFAULT 'p', p_content text DEFAULT 'text',
                                p_extra jsonb DEFAULT '{}'::jsonb)
RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
    SELECT jsonb_build_object('id', p_id, 'type', p_type, 'content', p_content,
                              'bbox', jsonb_build_object('x0', 0, 'y0', 0, 'x1', 0, 'y1', 0)) || p_extra
$$;
CREATE FUNCTION public._t_manifest(p_blocks jsonb)
RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
    SELECT jsonb_build_object('meta', jsonb_build_object('title', 'T', 'author', 'Ann', 'base_size', 12),
                              'blocks', p_blocks)
$$;
CREATE FUNCTION public._t_rev(p_book uuid)
RETURNS bigint LANGUAGE sql STABLE AS $$
    SELECT mv.revision FROM public.manifest_versions mv
      JOIN public.books b ON b.id = mv.book_id AND mv.version = b.current_version
     WHERE b.id = p_book
$$;
GRANT EXECUTE ON FUNCTION public._t_block(text, text, text, jsonb), public._t_manifest(jsonb),
                          public._t_rev(uuid) TO anon, authenticated, service_role;

SET LOCAL ROLE service_role;
SELECT * FROM public.record_parse_version('cccccccc-0000-4000-8000-000000000001', 1,
    public._t_manifest(jsonb_build_array(public._t_block('p1'), public._t_block('p2'))), '0.1.0');
RESET ROLE;

-- ---------------------------------------------------------------------------
-- Static checks
-- ---------------------------------------------------------------------------
SELECT has_table('private', 'save_manifest_rate', 'private.save_manifest_rate exists');
SELECT ok(NOT has_schema_privilege('anon', 'private', 'USAGE')
          AND NOT has_schema_privilege('authenticated', 'private', 'USAGE')
          AND NOT has_schema_privilege('service_role', 'private', 'USAGE'),
          'no API role has USAGE on the private schema');
SELECT ok(NOT has_table_privilege('anon', 'private.save_manifest_rate', 'SELECT,INSERT,UPDATE,DELETE')
          AND NOT has_table_privilege('authenticated', 'private.save_manifest_rate', 'SELECT,INSERT,UPDATE,DELETE')
          AND NOT has_table_privilege('service_role', 'private.save_manifest_rate', 'SELECT,INSERT,UPDATE,DELETE'),
          'no API role has privileges on the rate-limit counters');
SELECT ok(NOT has_function_privilege('authenticated', 'private.take_save_slot(uuid)', 'EXECUTE')
          AND NOT has_function_privilege('anon', 'private.take_save_slot(uuid)', 'EXECUTE'),
          'clients cannot call private.take_save_slot directly');
SELECT ok(has_function_privilege('authenticated', 'public.save_manifest(uuid,bigint,jsonb)', 'EXECUTE')
          AND has_function_privilege('authenticated', 'public.restore_version(uuid,integer,bigint)', 'EXECUTE')
          AND NOT has_function_privilege('anon', 'public.save_manifest(uuid,bigint,jsonb)', 'EXECUTE')
          AND NOT has_function_privilege('anon', 'public.restore_version(uuid,integer,bigint)', 'EXECUTE'),
          'save_manifest / restore_version privileges are unchanged');

-- ---------------------------------------------------------------------------
-- Rate limit (as C)
-- ---------------------------------------------------------------------------
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"33333333-3333-4333-8333-333333333333","role":"authenticated"}', true);
SELECT throws_ok($$ SELECT * FROM private.save_manifest_rate $$, '42501', NULL,
                 'the owner cannot read the rate-limit counters');

SELECT lives_ok($$
  DO $d$
  BEGIN
    FOR i IN 1..60 LOOP
      PERFORM * FROM public.save_manifest('cccccccc-0000-4000-8000-000000000001',
        public._t_rev('cccccccc-0000-4000-8000-000000000001'),
        public._t_manifest(jsonb_build_array(public._t_block('p1', 'p', 'save ' || i), public._t_block('p2'))));
    END LOOP;
  END
  $d$
$$, '60 saves within one minute are accepted');
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('cccccccc-0000-4000-8000-000000000001',
    public._t_rev('cccccccc-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('p1', 'p', 'save 61'))))
$$, 'P0001', 'rate_limited', 'the 61st save in the same minute fails with rate_limited');
SELECT is((SELECT manifest_data #>> '{blocks,0,content}' FROM public.codex_manifests
            WHERE book_id = 'cccccccc-0000-4000-8000-000000000001'),
          'save 60', 'the rate-limited save stored nothing');

-- Another user is counted separately (D gets not_found for C's book, not rate_limited).
SELECT set_config('request.jwt.claims',
                  '{"sub":"44444444-4444-4444-8444-444444444444","role":"authenticated"}', true);
SELECT throws_ok($$
  SELECT * FROM public.save_manifest('cccccccc-0000-4000-8000-000000000001', 1,
    public._t_manifest(jsonb_build_array(public._t_block('p1'))))
$$, 'P0001', 'not_found', 'the limit is per user');
RESET ROLE;

SELECT results_eq($$ SELECT saves FROM private.save_manifest_rate
                      WHERE user_id = '33333333-3333-4333-8333-333333333333' $$,
                  $$ VALUES (60) $$, 'C''s counter holds 60 saves (the rejected one is not counted)');
SELECT is((SELECT count(*)::int FROM private.save_manifest_rate
            WHERE user_id = '44444444-4444-4444-8444-444444444444'),
          0, 'a failed save does not count (its increment rolls back)');

-- A new window starts one minute after the previous one began.
UPDATE private.save_manifest_rate SET window_start = now() - interval '61 seconds'
 WHERE user_id = '33333333-3333-4333-8333-333333333333';
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"33333333-3333-4333-8333-333333333333","role":"authenticated"}', true);
SELECT lives_ok($$
  SELECT * FROM public.save_manifest('cccccccc-0000-4000-8000-000000000001',
    public._t_rev('cccccccc-0000-4000-8000-000000000001'),
    public._t_manifest(jsonb_build_array(public._t_block('p1', 'p', 'next minute'))))
$$, 'saving works again once the window has passed');
RESET ROLE;
SELECT results_eq($$ SELECT saves, window_start = now() FROM private.save_manifest_rate
                      WHERE user_id = '33333333-3333-4333-8333-333333333333' $$,
                  $$ VALUES (1, true) $$, 'the counter restarts at 1 in the new window');

-- ---------------------------------------------------------------------------
-- restore_version re-validates (as C)
-- ---------------------------------------------------------------------------
-- C one now has: 1 parse, 2 edit (current). Add versions 3 and 4 that break
-- the section 2 rules (stored directly as postgres, as an old parse might be).
INSERT INTO public.manifest_versions (book_id, version, source, asset_prefix, manifest)
VALUES ('cccccccc-0000-4000-8000-000000000001', 3, 'parse', 'p3',
        public._t_manifest(jsonb_build_array(public._t_block('bad id')))),
       ('cccccccc-0000-4000-8000-000000000001', 4, 'parse', 'p4',
        public._t_manifest(jsonb_build_array(public._t_block('long', 'p', repeat('x', 20001)))));

SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims',
                  '{"sub":"33333333-3333-4333-8333-333333333333","role":"authenticated"}', true);
SELECT throws_ok($$
  SELECT * FROM public.restore_version('cccccccc-0000-4000-8000-000000000001', 3,
    public._t_rev('cccccccc-0000-4000-8000-000000000001'))
$$, 'P0001', 'invalid_manifest', 'restoring a version with an invalid block id fails with invalid_manifest');
SELECT throws_ok($$
  SELECT * FROM public.restore_version('cccccccc-0000-4000-8000-000000000001', 4,
    public._t_rev('cccccccc-0000-4000-8000-000000000001'))
$$, 'P0001', 'invalid_manifest', 'restoring a version over the content limit fails with invalid_manifest');
SELECT results_eq($$ SELECT b.current_version, (SELECT count(*)::int FROM public.manifest_versions mv
                                                  WHERE mv.book_id = b.id)
                       FROM public.books b WHERE b.id = 'cccccccc-0000-4000-8000-000000000001' $$,
                  $$ VALUES (2, 4) $$, 'a rejected restore writes nothing');
SELECT results_eq($$
  SELECT version FROM public.restore_version('cccccccc-0000-4000-8000-000000000001', 1,
    public._t_rev('cccccccc-0000-4000-8000-000000000001'))
$$, $$ VALUES (5) $$, 'restoring a valid version still works');
RESET ROLE;

-- ---------------------------------------------------------------------------
-- record_parse_version on a book that no longer exists (service_role)
-- ---------------------------------------------------------------------------
DELETE FROM public.books WHERE id = 'cccccccc-0000-4000-8000-000000000003';
SET LOCAL ROLE service_role;
SELECT throws_ok($$
  SELECT * FROM public.record_parse_version('cccccccc-0000-4000-8000-000000000003', 1,
    public._t_manifest(jsonb_build_array(public._t_block('p1'))), '0.1.0')
$$, 'P0001', 'not_found', 'record_parse_version on a deleted book fails with not_found');
SELECT throws_ok($$
  SELECT * FROM public.record_parse_version('cccccccc-0000-4000-8000-0000000000ff', 1,
    public._t_manifest(jsonb_build_array(public._t_block('p1'))), '0.1.0')
$$, 'P0001', 'not_found', 'record_parse_version on an unknown book fails with not_found');
RESET ROLE;
SELECT results_eq($$ SELECT (SELECT count(*)::int FROM public.manifest_versions
                              WHERE book_id = 'cccccccc-0000-4000-8000-000000000003'),
                            (SELECT count(*)::int FROM public.codex_manifests
                              WHERE book_id = 'cccccccc-0000-4000-8000-000000000003') $$,
                  $$ VALUES (0, 0) $$, 'nothing is stored for the deleted book');

SELECT * FROM finish();
ROLLBACK;
