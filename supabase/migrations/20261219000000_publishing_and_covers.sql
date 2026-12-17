-- Migration: Phase 3 publishing, covers and public reads
-- Target: Supabase (PostgreSQL 17).
-- Spec: docs/phase-3/CONTRACTS.md sections 2, 3 and 5. Notes: docs/phase-3/BACKEND.md.
--
--   1. books            + parsed_cover_prefix, custom_cover_id, current_publication;
--                       guards extended; is_published is server-only; slug is
--                       editable while unpublished (not_allowed / invalid_slug /
--                       slug_taken).
--   2. publications     one frozen public copy per book (hidden blocks removed,
--                       book meta merged at publish time).
--   3. RPCs             record_publication / clear_publication / take_publish_slot
--                       (service_role, used by the publish-book function),
--                       set_custom_cover (owners), get_published_book (anon),
--                       record_parse_version gains p_has_cover and validates.
--   4. save_manifest    never coalesces into the published version.
--   5. storage          public `published` bucket (service_role writes only);
--                       owner INSERT for book_images/<owner>/<book>/covers/.
--   6. public reads     the live codex_manifests / widgets public policies are
--                       dropped (anon loses SELECT on both); the "Public can view
--                       published books" policy on books is dropped too;
--                       published_books shows the frozen copy.
--   7. rate limit       20 publish/unpublish calls per user per hour (private).
--
-- Errors raised by the RPCs: SQLSTATE P0001, message = error code, DETAIL =
-- human text (same convention as 20261216000000).
-- Every function and table states its grants explicitly: Supabase's default
-- privileges give anon/authenticated EXECUTE on new functions and ALL on new
-- tables, so each REVOKE below matters.

-- =============================================================================
-- 1. BOOKS: new columns
-- =============================================================================

ALTER TABLE public.books
    ADD COLUMN IF NOT EXISTS parsed_cover_prefix text,
    ADD COLUMN IF NOT EXISTS custom_cover_id uuid,
    ADD COLUMN IF NOT EXISTS current_publication uuid;

ALTER TABLE public.books DROP CONSTRAINT IF EXISTS books_parsed_cover_prefix_format;
ALTER TABLE public.books ADD CONSTRAINT books_parsed_cover_prefix_format
    CHECK (parsed_cover_prefix IS NULL OR parsed_cover_prefix ~ '^p[1-9][0-9]{0,8}$');

-- =============================================================================
-- 2. PUBLICATIONS
-- =============================================================================

CREATE TABLE IF NOT EXISTS public.publications (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    book_id      uuid NOT NULL REFERENCES public.books (id) ON DELETE CASCADE,
    version      integer NOT NULL CHECK (version > 0),
    manifest     jsonb NOT NULL,
    cover        boolean NOT NULL DEFAULT false,
    published_at timestamptz NOT NULL DEFAULT now(),
    published_by uuid NULL REFERENCES public.profiles (id) ON DELETE SET NULL,
    CONSTRAINT publications_one_per_book UNIQUE (book_id)
);

COMMENT ON TABLE public.publications IS
    'The frozen public copy of a book (at most one per book). Written only by record_publication / '
    'clear_publication (service_role, publish-book function). Owners read their own row; the public '
    'reads through get_published_book() and published_books.';

ALTER TABLE public.books DROP CONSTRAINT IF EXISTS books_current_publication_fkey;
ALTER TABLE public.books ADD CONSTRAINT books_current_publication_fkey
    FOREIGN KEY (current_publication) REFERENCES public.publications (id) ON DELETE SET NULL;

-- Books that were marked published before this migration have no frozen copy:
-- they become private and must be published again through the function.
UPDATE public.books SET is_published = false
 WHERE is_published IS TRUE AND current_publication IS NULL;

-- A published book always has its publication (and the reverse is kept by the RPCs).
ALTER TABLE public.books DROP CONSTRAINT IF EXISTS books_published_has_publication;
ALTER TABLE public.books ADD CONSTRAINT books_published_has_publication
    CHECK (is_published IS NOT TRUE OR current_publication IS NOT NULL);

ALTER TABLE public.publications ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Owners can view their publications" ON public.publications;
CREATE POLICY "Owners can view their publications" ON public.publications
    FOR SELECT TO authenticated
    USING (EXISTS (
        SELECT 1 FROM public.books b
        WHERE b.id = publications.book_id
          AND b.owner_id = (SELECT auth.uid())
    ));

REVOKE ALL ON public.publications FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.publications TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.publications TO service_role;

-- =============================================================================
-- 3. BOOKS: privileges and guards
-- =============================================================================

-- Publishing goes through the publish-book function only.
REVOKE UPDATE (is_published) ON public.books FROM authenticated;
-- Slugs are editable while the book is unpublished (guard below).
GRANT UPDATE (slug) ON public.books TO authenticated;

-- The "Public can view published books" policy (core schema) let any signed-in
-- user read every column of other users' published books (original_pdf_url,
-- cover ids, live title...). The public reads published_books instead, and the
-- publish function compares owner_id explicitly anyway.
DROP POLICY IF EXISTS "Public can view published books" ON public.books;

-- True when another book already uses p_slug. SECURITY DEFINER because RLS
-- hides other users' books from the caller; the unique index would reveal
-- the same fact through a 23505, so this leaks nothing new.
CREATE OR REPLACE FUNCTION public.books_slug_in_use(p_slug text, p_book_id uuid)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT EXISTS (SELECT 1 FROM public.books b
                    WHERE b.slug = p_slug AND b.id IS DISTINCT FROM p_book_id);
$$;

-- Called from books_guard_update, which runs as the client role.
REVOKE ALL ON FUNCTION public.books_slug_in_use(text, uuid) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.books_slug_in_use(text, uuid) TO authenticated, service_role;

-- Insert guard: as in 20261216000000, plus the Phase 3 columns.
CREATE OR REPLACE FUNCTION public.books_guard_insert()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
    v_uid uuid := auth.uid();
    c_uuid constant text := '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}';
BEGIN
    IF public.is_trusted_writer() THEN
        RETURN NEW;
    END IF;

    IF v_uid IS NULL OR NEW.owner_id IS DISTINCT FROM v_uid THEN
        RAISE EXCEPTION 'books: owner_id must be the current user'
            USING ERRCODE = '42501';
    END IF;
    IF NEW.status IS DISTINCT FROM 'processing'::public.status_enum THEN
        RAISE EXCEPTION 'books: new books must have status ''processing'''
            USING ERRCODE = '42501';
    END IF;
    IF NEW.error_log IS NOT NULL THEN
        RAISE EXCEPTION 'books: error_log is set by the parser only'
            USING ERRCODE = '42501';
    END IF;
    IF NEW.current_version IS NOT NULL OR NEW.status_detail IS NOT NULL THEN
        RAISE EXCEPTION 'books: current_version and status_detail are set by the server only'
            USING ERRCODE = '42501';
    END IF;
    IF NEW.parsed_cover_prefix IS NOT NULL OR NEW.custom_cover_id IS NOT NULL
       OR NEW.current_publication IS NOT NULL THEN
        RAISE EXCEPTION 'books: cover and publication columns are set by the server only'
            USING ERRCODE = '42501';
    END IF;
    IF COALESCE(NEW.is_published, false) THEN
        RAISE EXCEPTION 'books: a new book cannot be published before it is parsed'
            USING ERRCODE = '42501';
    END IF;
    IF NEW.original_pdf_url IS NULL
       OR length(NEW.original_pdf_url) > 2048
       OR NEW.original_pdf_url !~ (
            '^https?://[^/?#[:space:]]+/storage/v1/object/public/raw_pdfs/'
            || v_uid::text || '/[a-z0-9]+(-[a-z0-9]+)*_' || c_uuid || '\.[pP][dD][fF]$')
    THEN
        RAISE EXCEPTION 'books: original_pdf_url must point into the caller''s raw_pdfs folder'
            USING ERRCODE = '42501';
    END IF;
    IF NEW.slug IS NULL OR length(NEW.slug) > 200
       OR NEW.slug !~ '^[a-z0-9]+(-[a-z0-9]+)*$' THEN
        RAISE EXCEPTION 'books: invalid slug' USING ERRCODE = '22023';
    END IF;

    NEW.created_at := now();
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

-- Update guard: server-only columns, plus the slug rules.
--   * slug change while published        -> P0001 not_allowed
--   * slug not ^[a-z0-9]+(-[a-z0-9]+)*$, or longer than 200 -> P0001 invalid_slug
--   * slug used by another book          -> P0001 slug_taken
--     (two concurrent renames to the same slug can still end in 23505 on
--      books_slug_key; the editor maps that to slug_taken too.)
CREATE OR REPLACE FUNCTION public.books_guard_update()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    IF public.is_trusted_writer() THEN
        RETURN NEW;
    END IF;

    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.owner_id IS DISTINCT FROM OLD.owner_id
       OR NEW.status IS DISTINCT FROM OLD.status
       OR NEW.error_log IS DISTINCT FROM OLD.error_log
       OR NEW.original_pdf_url IS DISTINCT FROM OLD.original_pdf_url
       OR NEW.created_at IS DISTINCT FROM OLD.created_at
       OR NEW.current_version IS DISTINCT FROM OLD.current_version
       OR NEW.status_detail IS DISTINCT FROM OLD.status_detail
       OR NEW.is_published IS DISTINCT FROM OLD.is_published
       OR NEW.current_publication IS DISTINCT FROM OLD.current_publication
       OR NEW.parsed_cover_prefix IS DISTINCT FROM OLD.parsed_cover_prefix
       OR NEW.custom_cover_id IS DISTINCT FROM OLD.custom_cover_id
    THEN
        RAISE EXCEPTION 'books: only editorial columns can be updated'
            USING ERRCODE = '42501';
    END IF;

    IF NEW.slug IS DISTINCT FROM OLD.slug THEN
        IF OLD.is_published IS TRUE THEN
            RAISE EXCEPTION 'not_allowed' USING ERRCODE = 'P0001',
                DETAIL = 'Unpublish the book before changing its address.';
        END IF;
        IF NEW.slug IS NULL OR length(NEW.slug) > 200
           OR NEW.slug !~ '^[a-z0-9]+(-[a-z0-9]+)*$' THEN
            RAISE EXCEPTION 'invalid_slug' USING ERRCODE = 'P0001',
                DETAIL = 'Use lowercase letters, digits and single hyphens (at most 200 characters).';
        END IF;
        IF public.books_slug_in_use(NEW.slug, NEW.id) THEN
            RAISE EXCEPTION 'slug_taken' USING ERRCODE = 'P0001',
                DETAIL = 'Another book already uses this address.';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

-- =============================================================================
-- 4. VALIDATION HELPERS
-- =============================================================================

-- The manifest without blocks marked properties.hidden = true.
CREATE OR REPLACE FUNCTION public.codex_strip_hidden(p_manifest jsonb)
RETURNS jsonb
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
SET search_path = ''
AS $$
    SELECT CASE
        WHEN jsonb_typeof(p_manifest -> 'blocks') = 'array' THEN
            jsonb_set(p_manifest, '{blocks}', COALESCE((
                SELECT jsonb_agg(e.b ORDER BY e.o)
                  FROM jsonb_array_elements(p_manifest -> 'blocks') WITH ORDINALITY AS e(b, o)
                 -- IS DISTINCT FROM: a block without properties gives NULL here
                 -- and must be kept (NOT (NULL) would drop it).
                 WHERE (e.b -> 'properties' -> 'hidden') IS DISTINCT FROM 'true'::jsonb
            ), '[]'::jsonb))
        ELSE p_manifest
    END;
$$;

REVOKE ALL ON FUNCTION public.codex_strip_hidden(jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.codex_strip_hidden(jsonb) TO service_role;

-- =============================================================================
-- 5. record_parse_version: + p_has_cover, + validation
-- =============================================================================

-- The old 4-argument function is replaced (not overloaded): a second overload
-- would make every 4-argument call ambiguous. p_has_cover has a DEFAULT, so
-- existing callers (positional SQL or PostgREST named arguments) keep working.
DROP FUNCTION IF EXISTS public.record_parse_version(uuid, integer, jsonb, text);

CREATE OR REPLACE FUNCTION public.record_parse_version(
    p_book_id uuid, p_version integer, p_manifest jsonb, p_parser_version text,
    p_has_cover boolean DEFAULT false)
RETURNS TABLE (version integer, revision bigint)
LANGUAGE plpgsql
VOLATILE
SET search_path = ''
AS $$
#variable_conflict use_column
DECLARE
    v_book public.books%ROWTYPE;
    v_next integer;
    v_revision bigint;
    v_manifest jsonb;
    v_problem text;
BEGIN
    SELECT * INTO v_book FROM public.books b WHERE b.id = p_book_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'not_found' USING ERRCODE = 'P0001', DETAIL = 'Book not found.';
    END IF;
    IF p_manifest IS NULL OR jsonb_typeof(p_manifest) <> 'object' THEN
        RAISE EXCEPTION 'invalid_manifest' USING ERRCODE = 'P0001',
            DETAIL = 'The manifest must be a JSON object.';
    END IF;

    SELECT COALESCE(max(mv.version), 0) + 1 INTO v_next
      FROM public.manifest_versions mv WHERE mv.book_id = p_book_id;
    IF p_version IS DISTINCT FROM v_next THEN
        RAISE EXCEPTION 'version_conflict' USING ERRCODE = 'P0001',
            DETAIL = format('Next version is %s.', v_next);
    END IF;

    -- Same rules as editor saves (phase-3 CONTRACTS section 1), so every
    -- parse version can be saved and restored.
    v_manifest := public.codex_merge_book_meta(p_manifest, v_book);
    v_problem := public.codex_manifest_problem(v_manifest);
    IF v_problem IS NOT NULL THEN
        RAISE EXCEPTION 'invalid_manifest' USING ERRCODE = 'P0001', DETAIL = v_problem;
    END IF;

    INSERT INTO public.manifest_versions AS mv
           (book_id, version, source, base_version, asset_prefix, manifest, parser_version, created_by)
    VALUES (p_book_id, v_next, 'parse', NULL, 'p' || v_next, v_manifest, p_parser_version, NULL)
    RETURNING mv.revision INTO v_revision;

    UPDATE public.books b
       SET current_version = v_next,
           status = 'completed'::public.status_enum,
           error_log = NULL,
           status_detail = NULL,
           parsed_cover_prefix = CASE WHEN p_has_cover IS TRUE THEN 'p' || v_next
                                      ELSE b.parsed_cover_prefix END
     WHERE b.id = p_book_id;

    PERFORM public.codex_after_version_write(p_book_id);
    RETURN QUERY SELECT v_next, v_revision;
END;
$$;

REVOKE ALL ON FUNCTION public.record_parse_version(uuid, integer, jsonb, text, boolean)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.record_parse_version(uuid, integer, jsonb, text, boolean) TO service_role;

-- =============================================================================
-- 6. save_manifest: never coalesce into the published version
-- =============================================================================
-- Same as 20261218000000, plus one condition: when the current version is the
-- one frozen into the publication, a save creates a new version. Otherwise an
-- autosave right after publishing would change the published version's
-- content under the same number, and the editor could not tell that the book
-- is ahead of its public copy (publication.version !== currentVersion).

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
       AND NOT EXISTS (SELECT 1 FROM public.publications p
                        WHERE p.book_id = p_book_id AND p.version = v_cur.version)
    THEN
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

REVOKE ALL ON FUNCTION public.save_manifest(uuid, bigint, jsonb) FROM PUBLIC, anon, service_role;
GRANT EXECUTE ON FUNCTION public.save_manifest(uuid, bigint, jsonb) TO authenticated;

-- =============================================================================
-- 7. PUBLISH RATE LIMIT
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS private;
REVOKE ALL ON SCHEMA private FROM PUBLIC, anon, authenticated, service_role;

-- One row per user: the start of the current one-hour window and the publish /
-- unpublish calls counted in it.
CREATE TABLE IF NOT EXISTS private.publish_rate (
    user_id      uuid PRIMARY KEY REFERENCES public.profiles (id) ON DELETE CASCADE,
    window_start timestamptz NOT NULL,
    calls        integer NOT NULL CHECK (calls >= 0)
);

REVOKE ALL ON private.publish_rate FROM PUBLIC, anon, authenticated, service_role;

COMMENT ON TABLE private.publish_rate IS
    'Per-user publish/unpublish counters (fixed one-hour window). Written only by take_publish_slot.';

CREATE OR REPLACE FUNCTION private.take_publish_slot(p_uid uuid)
RETURNS void
LANGUAGE plpgsql
VOLATILE
SET search_path = ''
AS $$
DECLARE
    c_limit  constant integer  := 20;
    c_window constant interval := interval '1 hour';
    v_calls  integer;
BEGIN
    INSERT INTO private.publish_rate AS r (user_id, window_start, calls)
    VALUES (p_uid, now(), 1)
    ON CONFLICT (user_id) DO UPDATE
       SET window_start = CASE WHEN r.window_start <= now() - c_window THEN now() ELSE r.window_start END,
           calls        = CASE WHEN r.window_start <= now() - c_window THEN 1 ELSE r.calls + 1 END
    RETURNING r.calls INTO v_calls;

    IF v_calls > c_limit THEN
        RAISE EXCEPTION 'rate_limited' USING ERRCODE = 'P0001',
            DETAIL = 'Too many publish or unpublish requests. Try again later.';
    END IF;
END;
$$;

REVOKE ALL ON FUNCTION private.take_publish_slot(uuid) FROM PUBLIC, anon, authenticated, service_role;

-- The publish function calls this first, in its own transaction, so every
-- attempt counts (including ones that fail later). service_role only; the
-- user id comes from the verified JWT in the function, never from the body.
CREATE OR REPLACE FUNCTION public.take_publish_slot(p_user_id uuid)
RETURNS void
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    IF p_user_id IS NULL OR NOT EXISTS (SELECT 1 FROM public.profiles p WHERE p.id = p_user_id) THEN
        RAISE EXCEPTION 'not_found' USING ERRCODE = 'P0001', DETAIL = 'User not found.';
    END IF;
    PERFORM private.take_publish_slot(p_user_id);
END;
$$;

REVOKE ALL ON FUNCTION public.take_publish_slot(uuid) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.take_publish_slot(uuid) TO service_role;

-- =============================================================================
-- 8. PUBLICATION RPCs (service_role)
-- =============================================================================

-- Effective cover key of a book row: 'covers/<custom id>', '<pN>' or NULL.
CREATE OR REPLACE FUNCTION public.codex_cover_key(p_book public.books)
RETURNS text
LANGUAGE sql
IMMUTABLE
SET search_path = ''
AS $$
    SELECT CASE
        WHEN (p_book).custom_cover_id IS NOT NULL THEN 'covers/' || (p_book).custom_cover_id::text
        ELSE (p_book).parsed_cover_prefix
    END;
$$;

REVOKE ALL ON FUNCTION public.codex_cover_key(public.books) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.codex_cover_key(public.books) TO service_role;

-- record_publication: freezes the book's current version as its publication.
-- The publish function has already copied the images and the cover to
-- published/<book>/<p_publication_id>/. The manifest is taken from the stored
-- version (never from the caller); p_version / p_revision / p_cover_key must
-- still describe the book, so nothing changed between the copy and this call
-- (else version_conflict and nothing is written). Replaces any previous
-- publication; returns its id as previous_id so the caller deletes its files.
CREATE OR REPLACE FUNCTION public.record_publication(
    p_book_id uuid, p_publication_id uuid, p_user_id uuid,
    p_version integer, p_revision bigint, p_cover_key text)
RETURNS TABLE (id uuid, version integer, published_at timestamptz, slug text, previous_id uuid)
LANGUAGE plpgsql
VOLATILE
SET search_path = ''
AS $$
#variable_conflict use_column
DECLARE
    v_book public.books%ROWTYPE;
    v_cur public.manifest_versions%ROWTYPE;
    v_manifest jsonb;
    v_problem text;
    v_prev uuid;
    v_at timestamptz := now();
BEGIN
    IF p_publication_id IS NULL OR p_user_id IS NULL THEN
        RAISE EXCEPTION 'not_found' USING ERRCODE = 'P0001', DETAIL = 'Book not found.';
    END IF;

    SELECT * INTO v_book FROM public.books b WHERE b.id = p_book_id FOR UPDATE;
    IF NOT FOUND OR v_book.owner_id IS DISTINCT FROM p_user_id THEN
        RAISE EXCEPTION 'not_found' USING ERRCODE = 'P0001', DETAIL = 'Book not found.';
    END IF;

    SELECT * INTO v_cur FROM public.manifest_versions mv
     WHERE mv.book_id = p_book_id AND mv.version = v_book.current_version;
    IF NOT FOUND
       OR p_version IS DISTINCT FROM v_cur.version
       OR p_revision IS DISTINCT FROM v_cur.revision
       OR p_cover_key IS DISTINCT FROM public.codex_cover_key(v_book)
    THEN
        RAISE EXCEPTION 'version_conflict' USING ERRCODE = 'P0001',
            DETAIL = 'The book changed while it was being published. Try again.';
    END IF;

    v_manifest := public.codex_merge_book_meta(public.codex_strip_hidden(v_cur.manifest), v_book);
    v_problem := public.codex_manifest_problem(v_manifest);
    IF v_problem IS NOT NULL THEN
        RAISE EXCEPTION 'invalid_manifest' USING ERRCODE = 'P0001', DETAIL = v_problem;
    END IF;

    v_prev := v_book.current_publication;

    -- Unlink first: the CHECK books_published_has_publication would refuse the
    -- ON DELETE SET NULL of the old row while is_published is still true.
    UPDATE public.books b SET is_published = false, current_publication = NULL WHERE b.id = p_book_id;
    DELETE FROM public.publications p WHERE p.book_id = p_book_id;
    INSERT INTO public.publications AS p (id, book_id, version, manifest, cover, published_at, published_by)
    VALUES (p_publication_id, p_book_id, v_cur.version, v_manifest, p_cover_key IS NOT NULL, v_at, p_user_id);
    UPDATE public.books b SET is_published = true, current_publication = p_publication_id
     WHERE b.id = p_book_id;

    RETURN QUERY SELECT p_publication_id, v_cur.version, v_at, v_book.slug, v_prev;
END;
$$;

-- clear_publication: unpublishes the book. Returns the removed publication's
-- id (NULL when the book was not published) so the caller deletes its files.
CREATE OR REPLACE FUNCTION public.clear_publication(p_book_id uuid, p_user_id uuid)
RETURNS uuid
LANGUAGE plpgsql
VOLATILE
SET search_path = ''
AS $$
DECLARE
    v_book public.books%ROWTYPE;
BEGIN
    SELECT * INTO v_book FROM public.books b WHERE b.id = p_book_id FOR UPDATE;
    IF NOT FOUND OR p_user_id IS NULL OR v_book.owner_id IS DISTINCT FROM p_user_id THEN
        RAISE EXCEPTION 'not_found' USING ERRCODE = 'P0001', DETAIL = 'Book not found.';
    END IF;

    UPDATE public.books b SET is_published = false, current_publication = NULL WHERE b.id = p_book_id;
    DELETE FROM public.publications p WHERE p.book_id = p_book_id;
    RETURN v_book.current_publication;
END;
$$;

REVOKE ALL ON FUNCTION public.record_publication(uuid, uuid, uuid, integer, bigint, text)
    FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.clear_publication(uuid, uuid) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.record_publication(uuid, uuid, uuid, integer, bigint, text) TO service_role;
GRANT EXECUTE ON FUNCTION public.clear_publication(uuid, uuid) TO service_role;

-- =============================================================================
-- 9. CUSTOM COVERS
-- =============================================================================

-- Owners upload <owner>/<book>/covers/<uuid>.webp, <uuid>-192.png and
-- <uuid>-512.png into book_images, for their own books only. No UPDATE policy,
-- so files cannot be overwritten. Size / MIME are checked here when Storage
-- passes the metadata with the insert, and always by set_custom_cover.
DROP POLICY IF EXISTS "Owners can upload custom covers" ON storage.objects;
CREATE POLICY "Owners can upload custom covers" ON storage.objects
    FOR INSERT TO authenticated
    WITH CHECK (
        bucket_id = 'book_images'
        AND array_length(storage.foldername(objects.name), 1) = 3
        AND (storage.foldername(objects.name))[1] = (SELECT auth.uid())::text
        AND (storage.foldername(objects.name))[3] = 'covers'
        AND storage.filename(objects.name)
            ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(\.webp|-192\.png|-512\.png)$'
        AND EXISTS (SELECT 1 FROM public.books b
                     WHERE b.id::text = (storage.foldername(objects.name))[2]
                       AND b.owner_id = (SELECT auth.uid()))
        AND CASE WHEN objects.metadata IS NULL OR (objects.metadata ->> 'size') IS NULL THEN true
                 WHEN (objects.metadata ->> 'size') ~ '^[0-9]{1,12}$'
                     THEN (objects.metadata ->> 'size')::bigint <= 5242880
                 ELSE false END
        AND CASE WHEN objects.metadata IS NULL OR (objects.metadata ->> 'mimetype') IS NULL THEN true
                 ELSE (objects.metadata ->> 'mimetype') IN ('image/webp', 'image/png', 'image/jpeg') END
    );

-- set_custom_cover: owner sets (p_cover_id) or clears (NULL) the custom cover.
-- The three files must exist under the owner's covers/ folder, at most 5 MB
-- each, webp for the cover and png for the icons. Clearing or replacing does
-- not delete files: the editor removes the old ones through the Storage API.
CREATE OR REPLACE FUNCTION public.set_custom_cover(p_book_id uuid, p_cover_id uuid)
RETURNS void
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    c_max_bytes constant bigint := 5242880;
    v_uid uuid := auth.uid();
    v_book public.books%ROWTYPE;
    v_prefix text;
    v_ok integer;
BEGIN
    IF v_uid IS NULL THEN
        RAISE EXCEPTION 'not_found' USING ERRCODE = 'P0001', DETAIL = 'Book not found.';
    END IF;

    SELECT * INTO v_book FROM public.books b WHERE b.id = p_book_id FOR UPDATE;
    IF NOT FOUND OR v_book.owner_id IS DISTINCT FROM v_uid THEN
        RAISE EXCEPTION 'not_found' USING ERRCODE = 'P0001', DETAIL = 'Book not found.';
    END IF;

    IF p_cover_id IS NOT NULL THEN
        v_prefix := v_uid::text || '/' || p_book_id::text || '/covers/' || p_cover_id::text;
        SELECT count(*) INTO v_ok
          FROM storage.objects o
         WHERE o.bucket_id = 'book_images'
           AND o.name IN (v_prefix || '.webp', v_prefix || '-192.png', v_prefix || '-512.png')
           AND CASE WHEN (o.metadata ->> 'size') ~ '^[0-9]{1,12}$'
                    THEN (o.metadata ->> 'size')::bigint <= c_max_bytes
                    ELSE false END
           AND (o.metadata ->> 'mimetype') = CASE WHEN o.name LIKE '%.webp' THEN 'image/webp'
                                                  ELSE 'image/png' END;
        IF v_ok <> 3 THEN
            RAISE EXCEPTION 'invalid_file' USING ERRCODE = 'P0001',
                DETAIL = 'The cover files are missing, larger than 5 MB, or of the wrong type.';
        END IF;
    END IF;

    UPDATE public.books b SET custom_cover_id = p_cover_id WHERE b.id = p_book_id;
END;
$$;

REVOKE ALL ON FUNCTION public.set_custom_cover(uuid, uuid) FROM PUBLIC, anon, service_role;
GRANT EXECUTE ON FUNCTION public.set_custom_cover(uuid, uuid) TO authenticated;

-- =============================================================================
-- 10. STORAGE: public `published` bucket
-- =============================================================================
-- Public read through /storage/v1/object/public/published/<path>. No policies
-- at all: anon and authenticated can neither write nor list; only
-- service_role (the publish function, the sweep) writes.

INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES ('published', 'published', true, 10485760, ARRAY['image/webp', 'image/png', 'image/jpeg'])
ON CONFLICT (id) DO UPDATE
   SET public = true,
       file_size_limit = EXCLUDED.file_size_limit,
       allowed_mime_types = EXCLUDED.allowed_mime_types;

-- =============================================================================
-- 11. PUBLIC READS
-- =============================================================================

-- Live data must never be public: the reader reads the frozen copy only.
DROP POLICY IF EXISTS "Public can view manifests for published books" ON public.codex_manifests;
DROP POLICY IF EXISTS "Public can view widgets for published books" ON public.widgets;
REVOKE SELECT ON public.codex_manifests FROM anon;
REVOKE SELECT ON public.widgets FROM anon;

-- get_published_book: the hosted reader's only data source. NULL for unknown
-- and unpublished slugs alike.
CREATE OR REPLACE FUNCTION public.get_published_book(p_slug text)
RETURNS jsonb
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT jsonb_build_object(
               'book_id', b.id,
               'publication_id', p.id,
               'slug', b.slug,
               'published_at', p.published_at,
               'manifest', p.manifest,
               'has_cover', p.cover,
               'asset_base', 'published/' || b.id::text || '/' || p.id::text || '/')
      FROM public.books b
      JOIN public.publications p ON p.id = b.current_publication AND p.book_id = b.id
     WHERE p_slug IS NOT NULL
       AND length(p_slug) <= 200
       AND b.slug = p_slug
       AND b.is_published IS TRUE;
$$;

REVOKE ALL ON FUNCTION public.get_published_book(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.get_published_book(text) TO anon, authenticated, service_role;

-- published_books: the frozen public settings (from the publication's meta),
-- never the live books columns, so unpublished edits stay private.
-- Same leading columns as before (CREATE OR REPLACE VIEW only appends);
-- updated_at is now the publication time.
CREATE OR REPLACE VIEW public.published_books
WITH (security_invoker = false) AS
    SELECT b.id,
           b.slug,
           (p.manifest #>> '{meta,title}')            AS title,
           (p.manifest #>> '{meta,description}')      AS description,
           (p.manifest #>> '{meta,author}')           AS author,
           (p.manifest #>> '{meta,seo,title}')        AS seo_title,
           (p.manifest #>> '{meta,seo,description}')  AS seo_description,
           CASE WHEN jsonb_typeof(p.manifest #> '{meta,seo,keywords}') = 'array'
                THEN ARRAY(SELECT jsonb_array_elements_text(p.manifest #> '{meta,seo,keywords}'))
                ELSE '{}'::text[] END                  AS seo_tags,
           p.published_at                             AS updated_at,
           p.id                                       AS publication_id,
           p.published_at,
           p.cover                                    AS has_cover
      FROM public.books b
      JOIN public.publications p ON p.id = b.current_publication AND p.book_id = b.id
     WHERE b.is_published IS TRUE;

REVOKE ALL ON public.published_books FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.published_books TO anon, authenticated, service_role;
