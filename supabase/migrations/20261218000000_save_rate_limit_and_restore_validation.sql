-- Migration: Phase 2 cleanup (database follow-ups)
--   1. save_manifest is rate-limited per user: at most 60 successful saves in
--      a one-minute window. The editor autosaves about 1.5 s after the last
--      change (at most ~40 saves a minute while typing), so normal editing
--      never reaches the limit. Over the limit the RPC raises 'rate_limited'
--      (SQLSTATE P0001), which the editor already maps to BackendError
--      'rate_limited' and retries with backoff (editor/src/data/supabaseErrors.ts).
--      The counters live in private.save_manifest_rate, which no client role
--      can reach (the private schema has no USAGE for anon, authenticated or
--      service_role, and PostgREST does not serve it).
--   2. restore_version re-validates the version it restores with
--      codex_manifest_problem(), the same schema and limit checks as
--      save_manifest. A version that fails them (for example a parse version
--      that breaks a CONTRACTS.md section 2 rule) gives 'invalid_manifest'
--      and nothing is written.
--
-- record_parse_version is unchanged: it already locks the books row and raises
-- 'not_found' (P0001) without writing anything when the book no longer exists.
-- supabase/tests/database/save_rate_limit_and_restore.test.sql covers that
-- case; scripts/sync_manifest.py now removes its own uploads when it gets it.

-- =============================================================================
-- 1. Rate limit counters
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS private;
REVOKE ALL ON SCHEMA private FROM PUBLIC, anon, authenticated, service_role;

-- One row per user: the start of the current window and the saves counted in it.
-- Only successful saves are counted: a save that raises (conflict, invalid
-- manifest, rate limit) rolls back its own increment with the transaction.
CREATE TABLE IF NOT EXISTS private.save_manifest_rate (
    user_id      uuid PRIMARY KEY REFERENCES public.profiles (id) ON DELETE CASCADE,
    window_start timestamptz NOT NULL,
    saves        integer NOT NULL CHECK (saves >= 0)
);

REVOKE ALL ON private.save_manifest_rate FROM PUBLIC, anon, authenticated, service_role;

COMMENT ON TABLE private.save_manifest_rate IS
    'Per-user save_manifest counters (fixed one-minute window). Written only by save_manifest.';

-- Takes one save slot for p_uid, or raises rate_limited. Called by
-- save_manifest (SECURITY DEFINER, so it runs as the function owner).
CREATE OR REPLACE FUNCTION private.take_save_slot(p_uid uuid)
RETURNS void
LANGUAGE plpgsql
VOLATILE
SET search_path = ''
AS $$
DECLARE
    c_limit  constant integer  := 60;
    c_window constant interval := interval '1 minute';
    v_saves  integer;
BEGIN
    INSERT INTO private.save_manifest_rate AS r (user_id, window_start, saves)
    VALUES (p_uid, now(), 1)
    ON CONFLICT (user_id) DO UPDATE
       SET window_start = CASE WHEN r.window_start <= now() - c_window THEN now() ELSE r.window_start END,
           saves        = CASE WHEN r.window_start <= now() - c_window THEN 1 ELSE r.saves + 1 END
    RETURNING r.saves INTO v_saves;

    IF v_saves > c_limit THEN
        RAISE EXCEPTION 'rate_limited' USING ERRCODE = 'P0001',
            DETAIL = 'Too many saves in a short time. Codex will try again in a moment.';
    END IF;
END;
$$;

REVOKE ALL ON FUNCTION private.take_save_slot(uuid) FROM PUBLIC, anon, authenticated, service_role;

-- =============================================================================
-- 2. save_manifest: same as 20261216000000, plus the rate limit
-- =============================================================================

CREATE OR REPLACE FUNCTION public.save_manifest(p_book_id uuid, p_base_revision bigint, p_manifest jsonb)
RETURNS TABLE (version integer, revision bigint)
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = ''
AS $$
#variable_conflict use_column
DECLARE
    c_coalesce_window constant interval := interval '15 minutes';
    v_uid uuid := auth.uid();
    v_book public.books%ROWTYPE;
    v_cur public.manifest_versions%ROWTYPE;
    v_problem text;
    v_manifest jsonb;
    v_version integer;
    v_revision bigint;
BEGIN
    IF v_uid IS NULL THEN
        RAISE EXCEPTION 'not_found' USING ERRCODE = 'P0001', DETAIL = 'Book not found.';
    END IF;

    -- Before any other work, so floods are cut off early.
    PERFORM private.take_save_slot(v_uid);

    SELECT * INTO v_book FROM public.books b WHERE b.id = p_book_id FOR UPDATE;
    IF NOT FOUND OR v_book.owner_id IS DISTINCT FROM v_uid THEN
        RAISE EXCEPTION 'not_found' USING ERRCODE = 'P0001', DETAIL = 'Book not found.';
    END IF;

    SELECT * INTO v_cur FROM public.manifest_versions mv
     WHERE mv.book_id = p_book_id AND mv.version = v_book.current_version;
    IF NOT FOUND OR p_base_revision IS DISTINCT FROM v_cur.revision THEN
        RAISE EXCEPTION 'version_conflict' USING ERRCODE = 'P0001',
            DETAIL = 'The book changed since it was loaded. Reload to get the latest version.';
    END IF;

    v_problem := public.codex_manifest_problem(p_manifest);
    IF v_problem IS NOT NULL THEN
        RAISE EXCEPTION 'invalid_manifest' USING ERRCODE = 'P0001', DETAIL = v_problem;
    END IF;

    v_manifest := public.codex_merge_book_meta(p_manifest, v_book);

    IF v_cur.source = 'edit'
       AND v_cur.created_by = v_uid
       AND v_cur.updated_at > now() - c_coalesce_window
    THEN
        -- Autosave coalescing: same version number, new revision (trigger).
        UPDATE public.manifest_versions mv
           SET manifest = v_manifest
         WHERE mv.id = v_cur.id
        RETURNING mv.version, mv.revision INTO v_version, v_revision;
    ELSE
        SELECT COALESCE(max(mv.version), 0) + 1 INTO v_version
          FROM public.manifest_versions mv WHERE mv.book_id = p_book_id;
        INSERT INTO public.manifest_versions AS mv
               (book_id, version, source, base_version, asset_prefix, manifest, parser_version, created_by)
        VALUES (p_book_id, v_version, 'edit', v_cur.version, v_cur.asset_prefix, v_manifest,
                v_cur.parser_version, v_uid)
        RETURNING mv.revision INTO v_revision;
        UPDATE public.books b SET current_version = v_version WHERE b.id = p_book_id;
    END IF;

    PERFORM public.codex_after_version_write(p_book_id);
    RETURN QUERY SELECT v_version, v_revision;
END;
$$;

-- =============================================================================
-- 3. restore_version: same as 20261216000000, plus re-validation
-- =============================================================================

CREATE OR REPLACE FUNCTION public.restore_version(p_book_id uuid, p_version integer, p_base_revision bigint)
RETURNS TABLE (version integer, revision bigint)
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = ''
AS $$
#variable_conflict use_column
DECLARE
    v_uid uuid := auth.uid();
    v_book public.books%ROWTYPE;
    v_cur public.manifest_versions%ROWTYPE;
    v_target public.manifest_versions%ROWTYPE;
    v_problem text;
    v_version integer;
    v_revision bigint;
BEGIN
    IF v_uid IS NULL THEN
        RAISE EXCEPTION 'not_found' USING ERRCODE = 'P0001', DETAIL = 'Book not found.';
    END IF;

    SELECT * INTO v_book FROM public.books b WHERE b.id = p_book_id FOR UPDATE;
    IF NOT FOUND OR v_book.owner_id IS DISTINCT FROM v_uid THEN
        RAISE EXCEPTION 'not_found' USING ERRCODE = 'P0001', DETAIL = 'Book not found.';
    END IF;

    SELECT * INTO v_cur FROM public.manifest_versions mv
     WHERE mv.book_id = p_book_id AND mv.version = v_book.current_version;
    IF NOT FOUND OR p_base_revision IS DISTINCT FROM v_cur.revision THEN
        RAISE EXCEPTION 'version_conflict' USING ERRCODE = 'P0001',
            DETAIL = 'The book changed since it was loaded. Reload to get the latest version.';
    END IF;

    SELECT * INTO v_target FROM public.manifest_versions mv
     WHERE mv.book_id = p_book_id AND mv.version = p_version;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'not_found' USING ERRCODE = 'P0001', DETAIL = 'Version not found.';
    END IF;

    -- Same checks as save_manifest: the restored copy becomes the current,
    -- editable version, so it must be one the editor could have saved.
    v_problem := public.codex_manifest_problem(v_target.manifest);
    IF v_problem IS NOT NULL THEN
        RAISE EXCEPTION 'invalid_manifest' USING ERRCODE = 'P0001', DETAIL = v_problem;
    END IF;

    SELECT COALESCE(max(mv.version), 0) + 1 INTO v_version
      FROM public.manifest_versions mv WHERE mv.book_id = p_book_id;
    INSERT INTO public.manifest_versions AS mv
           (book_id, version, source, base_version, asset_prefix, manifest, parser_version, created_by)
    VALUES (p_book_id, v_version, 'revert', v_cur.version, v_target.asset_prefix,
            public.codex_merge_book_meta(v_target.manifest, v_book), v_target.parser_version, v_uid)
    RETURNING mv.revision INTO v_revision;
    UPDATE public.books b SET current_version = v_version WHERE b.id = p_book_id;

    PERFORM public.codex_after_version_write(p_book_id);
    RETURN QUERY SELECT v_version, v_revision;
END;
$$;

-- CREATE OR REPLACE keeps the existing privileges; restate them explicitly.
REVOKE ALL ON FUNCTION public.save_manifest(uuid, bigint, jsonb) FROM PUBLIC, anon, service_role;
REVOKE ALL ON FUNCTION public.restore_version(uuid, integer, bigint) FROM PUBLIC, anon, service_role;
GRANT EXECUTE ON FUNCTION public.save_manifest(uuid, bigint, jsonb) TO authenticated;
GRANT EXECUTE ON FUNCTION public.restore_version(uuid, integer, bigint) TO authenticated;
