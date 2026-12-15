-- Migration: Security hardening (books / manifests / widgets / storage / parse rate limit)
-- Target: Supabase (PostgreSQL 17)
--
-- Closes gaps left by the original "FOR ALL" owner policies:
--   1. books            owners may only INSERT a well-formed, unprocessed book and
--                       may only UPDATE editorial columns. Pipeline columns
--                       (status, error_log, original_pdf_url, ...) are written by
--                       service_role (parser) or by request_parse() only.
--   2. codex_manifests  read-only for owners; written by service_role only.
--      widgets          owner writes kept, but scoped explicitly and size-limited.
--   3. storage          size / MIME limits on both buckets; folder policies
--                       rewritten so they never cast user-controlled names.
--   4. parse_requests   + request_parse(): per-book cooldown and per-user daily
--                       cap for parser dispatches (GitHub Actions minutes).
--   5. profiles         owners read their own profile and may update only
--                       full_name / organization_name / avatar_url; plan_level
--                       and id are trusted-role only; no client INSERT/DELETE.
--
-- "Trusted" roles below = postgres, service_role, supabase_admin. Everything
-- else (authenticated, anon, any future role) is treated as untrusted, so the
-- guards fail closed. SECURITY DEFINER functions owned by postgres (the
-- hybrid-sync trigger, request_parse) run as postgres and are trusted.
--
-- The statements are written to be re-runnable (DROP ... IF EXISTS,
-- CREATE OR REPLACE, IF NOT EXISTS).
--
-- Grants are stated explicitly for every role. Older Supabase projects give
-- anon/authenticated/service_role ALL on new public tables by default; newer
-- ones (and the current local CLI stack) give no table privileges at all.
-- Explicit REVOKE + GRANT makes the result identical in both cases.

-- =============================================================================
-- 0. Shared helper
-- =============================================================================

-- True when the current SQL role is allowed to write pipeline-owned columns.
-- SECURITY INVOKER on purpose: it must see the *calling* role.
CREATE OR REPLACE FUNCTION public.is_trusted_writer()
RETURNS boolean
LANGUAGE sql
STABLE
SET search_path = ''
AS $$
    SELECT current_user IN ('postgres', 'service_role', 'supabase_admin');
$$;

-- Called from triggers running as the client role, so it must be executable.
REVOKE ALL ON FUNCTION public.is_trusted_writer() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.is_trusted_writer() TO anon, authenticated, service_role;

COMMENT ON FUNCTION public.is_trusted_writer() IS
    'True for postgres/service_role/supabase_admin (parser, migrations, SECURITY DEFINER functions). Used by the books guard triggers.';

-- =============================================================================
-- 1. BOOKS
-- =============================================================================

-- 1a. Replace the FOR ALL owner policy with explicit per-command policies.
--     The "Public can view published books" SELECT policy is kept as is.
DROP POLICY IF EXISTS "Users can manage their own books" ON public.books;
DROP POLICY IF EXISTS "Owners can view their books" ON public.books;
DROP POLICY IF EXISTS "Owners can create books" ON public.books;
DROP POLICY IF EXISTS "Owners can update their books" ON public.books;
DROP POLICY IF EXISTS "Owners can delete their books" ON public.books;

CREATE POLICY "Owners can view their books" ON public.books
    FOR SELECT TO authenticated
    USING ((SELECT auth.uid()) = owner_id);

CREATE POLICY "Owners can create books" ON public.books
    FOR INSERT TO authenticated
    WITH CHECK ((SELECT auth.uid()) = owner_id);

CREATE POLICY "Owners can update their books" ON public.books
    FOR UPDATE TO authenticated
    USING ((SELECT auth.uid()) = owner_id)
    WITH CHECK ((SELECT auth.uid()) = owner_id);

-- Deleting a book cascades to codex_manifests and widgets (ON DELETE CASCADE;
-- referential actions run as the table owner, so the read-only manifest
-- policy below does not block it).
CREATE POLICY "Owners can delete their books" ON public.books
    FOR DELETE TO authenticated
    USING ((SELECT auth.uid()) = owner_id);

-- 1b. Table privileges.
--     anon never writes books. authenticated keeps INSERT/DELETE (RLS + the
--     insert guard below apply) but may UPDATE editorial columns only.
--     Editorial = title, description, author, seo_*, is_published.
--     Not updatable by users:
--       id, owner_id, created_at, updated_at  identity / bookkeeping
--       status, error_log                      pipeline state (parser/request_parse)
--       original_pdf_url                       checked by trigger-parser and the
--                                              parser's download step; changing it
--                                              after creation would let a book
--                                              point at a different object
--       slug                                   immutable after creation: it is the
--                                              public URL of a published book
--                                              (links/static builds would break)
--                                              and is globally UNIQUE, so free
--                                              renames enable slug squatting. A
--                                              future editor can add a validated
--                                              rename RPC if needed.
REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON public.books FROM anon;
REVOKE UPDATE, TRUNCATE, REFERENCES, TRIGGER ON public.books FROM authenticated;
GRANT SELECT ON public.books TO anon;  -- RLS: published books only
GRANT SELECT, INSERT, DELETE ON public.books TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.books TO service_role;
GRANT UPDATE (title, description, author, seo_title, seo_description, seo_tags, is_published)
    ON public.books TO authenticated;

-- 1c. INSERT guard (defence in depth on top of RLS and privileges).
--     The admin app inserts: owner_id, title, slug, original_pdf_url
--     (= getPublicUrl(): <SUPABASE_URL>/storage/v1/object/public/raw_pdfs/<uid>/<name>_<uuid>.pdf)
--     and status = 'processing'. Path pattern kept in sync with
--     supabase/functions/trigger-parser/validation.ts and scripts/pipeline_security.py.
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
    -- Same shape the admin app generates ("<sanitized-name>-<millis>").
    IF NEW.slug IS NULL OR length(NEW.slug) > 200
       OR NEW.slug !~ '^[a-z0-9]+(-[a-z0-9]+)*$' THEN
        RAISE EXCEPTION 'books: invalid slug' USING ERRCODE = '22023';
    END IF;

    -- Bookkeeping columns are always server-assigned for user inserts.
    NEW.created_at := now();
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS books_guard_insert ON public.books;
CREATE TRIGGER books_guard_insert
    BEFORE INSERT ON public.books
    FOR EACH ROW EXECUTE FUNCTION public.books_guard_insert();

-- 1d. UPDATE guard: rejects changes to protected columns by untrusted roles,
--     even if column privileges are ever widened again (e.g. a blanket
--     "GRANT ALL"). updated_at is not checked here: set_books_updated_at
--     (fires after this trigger, triggers run in name order) overwrites it.
--     request_parse() and trg_sync_books_to_manifest run as postgres (trusted).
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
       OR NEW.slug IS DISTINCT FROM OLD.slug
       OR NEW.status IS DISTINCT FROM OLD.status
       OR NEW.error_log IS DISTINCT FROM OLD.error_log
       OR NEW.original_pdf_url IS DISTINCT FROM OLD.original_pdf_url
       OR NEW.created_at IS DISTINCT FROM OLD.created_at
    THEN
        RAISE EXCEPTION 'books: only editorial columns can be updated'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS books_guard_update ON public.books;
CREATE TRIGGER books_guard_update
    BEFORE UPDATE ON public.books
    FOR EACH ROW EXECUTE FUNCTION public.books_guard_update();

-- =============================================================================
-- 2. CODEX_MANIFESTS (read-only for clients) and WIDGETS
-- =============================================================================

-- 2a. Manifests: owners read their own; the public reads published ones
--     ("Public can view manifests for published books" is kept). Writes come
--     only from service_role (scripts/sync_manifest.py, which validates the
--     manifest against CodexManifest first) and from the SECURITY DEFINER
--     hybrid-sync trigger on books (editorial meta fields only).
DROP POLICY IF EXISTS "Users can manage manifests for their books" ON public.codex_manifests;
DROP POLICY IF EXISTS "Owners can view manifests for their books" ON public.codex_manifests;

CREATE POLICY "Owners can view manifests for their books" ON public.codex_manifests
    FOR SELECT TO authenticated
    USING (EXISTS (
        SELECT 1 FROM public.books b
        WHERE b.id = codex_manifests.book_id
          AND b.owner_id = (SELECT auth.uid())
    ));

REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER
    ON public.codex_manifests FROM anon, authenticated;
GRANT SELECT ON public.codex_manifests TO anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.codex_manifests TO service_role;

COMMENT ON TABLE public.codex_manifests IS
    'Parser output. Clients have SELECT only (owner, or anyone when the book is published). '
    'Writes: service_role (parser sync, schema-validated) and the sync_books_to_manifest trigger. '
    'The future React editor MUST save manifests through a validated server-side path '
    '(RPC or edge function that re-validates against the CodexManifest schema), never by '
    'direct table writes; published manifests are public.';

-- 2b. Widgets: owner writes stay allowed (this is the editing feature; widget
--     config is small, per-block and the reader renders it through typed
--     components, e.g. YouTubeEmbed builds the URL from an id). The FOR ALL
--     policy already had no cross-tenant path (WITH CHECK defaulted to USING),
--     but it is replaced with explicit per-command policies limited to
--     authenticated, and anon loses write privileges. Size limits stop the
--     table being used as free public blob storage. NOT VALID: existing rows
--     are not re-checked (so the migration cannot fail on old data), new and
--     updated rows are.
DROP POLICY IF EXISTS "Users can manage widgets for their books" ON public.widgets;
DROP POLICY IF EXISTS "Owners can view widgets for their books" ON public.widgets;
DROP POLICY IF EXISTS "Owners can create widgets for their books" ON public.widgets;
DROP POLICY IF EXISTS "Owners can update widgets for their books" ON public.widgets;
DROP POLICY IF EXISTS "Owners can delete widgets for their books" ON public.widgets;

CREATE POLICY "Owners can view widgets for their books" ON public.widgets
    FOR SELECT TO authenticated
    USING (EXISTS (SELECT 1 FROM public.books b
                   WHERE b.id = widgets.book_id AND b.owner_id = (SELECT auth.uid())));
CREATE POLICY "Owners can create widgets for their books" ON public.widgets
    FOR INSERT TO authenticated
    WITH CHECK (EXISTS (SELECT 1 FROM public.books b
                        WHERE b.id = widgets.book_id AND b.owner_id = (SELECT auth.uid())));
CREATE POLICY "Owners can update widgets for their books" ON public.widgets
    FOR UPDATE TO authenticated
    USING (EXISTS (SELECT 1 FROM public.books b
                   WHERE b.id = widgets.book_id AND b.owner_id = (SELECT auth.uid())))
    WITH CHECK (EXISTS (SELECT 1 FROM public.books b
                        WHERE b.id = widgets.book_id AND b.owner_id = (SELECT auth.uid())));
CREATE POLICY "Owners can delete widgets for their books" ON public.widgets
    FOR DELETE TO authenticated
    USING (EXISTS (SELECT 1 FROM public.books b
                   WHERE b.id = widgets.book_id AND b.owner_id = (SELECT auth.uid())));

REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON public.widgets FROM anon;
REVOKE TRUNCATE, REFERENCES, TRIGGER ON public.widgets FROM authenticated;
GRANT SELECT ON public.widgets TO anon;  -- RLS: published books only
GRANT SELECT, INSERT, UPDATE, DELETE ON public.widgets TO authenticated, service_role;

ALTER TABLE public.widgets DROP CONSTRAINT IF EXISTS widgets_size_limits;
ALTER TABLE public.widgets ADD CONSTRAINT widgets_size_limits CHECK (
    length(block_id) <= 200
    AND length(type) <= 64
    AND (config IS NULL OR octet_length(config::text) <= 16384)
) NOT VALID;

-- =============================================================================
-- 3. STORAGE
-- =============================================================================

-- 3a. Bucket limits.
--   raw_pdfs:    50 MiB (Supabase free tier's global per-file upload cap; raising
--                it on a paid plan also needs the project-level limit raised),
--                PDFs only. scripts/download_pdf.py independently caps downloads
--                at 100 MiB and checks the %PDF- magic bytes.
--   book_assets: public bucket, 10 MiB, raster images and web fonts only. SVG is
--                deliberately excluded: it can carry script and this bucket is
--                served publicly.
UPDATE storage.buckets
   SET file_size_limit = 52428800,
       allowed_mime_types = ARRAY['application/pdf']
 WHERE id = 'raw_pdfs';

UPDATE storage.buckets
   SET file_size_limit = 10485760,
       allowed_mime_types = ARRAY['image/png', 'image/jpeg', 'image/webp', 'image/gif',
                                  'image/avif', 'font/woff', 'font/woff2']
 WHERE id = 'book_assets';

-- 3b. Object policies. Rewritten to compare the first folder as TEXT: the old
--     policies cast it to uuid, so a single object with a non-UUID folder name
--     made every policy evaluation over that bucket error out.
--     raw_pdfs: owner (by folder) can insert/read/delete; no UPDATE policy, so
--     objects cannot be overwritten (upsert) after upload. service_role bypasses RLS.
DROP POLICY IF EXISTS "Users can upload their own PDFs" ON storage.objects;
DROP POLICY IF EXISTS "Users can view their own PDFs" ON storage.objects;
DROP POLICY IF EXISTS "Users can delete their own PDFs" ON storage.objects;

CREATE POLICY "Users can upload their own PDFs" ON storage.objects
    FOR INSERT TO authenticated
    WITH CHECK (bucket_id = 'raw_pdfs'
                AND (storage.foldername(name))[1] = (SELECT auth.uid())::text);
CREATE POLICY "Users can view their own PDFs" ON storage.objects
    FOR SELECT TO authenticated
    USING (bucket_id = 'raw_pdfs'
           AND (storage.foldername(name))[1] = (SELECT auth.uid())::text);
CREATE POLICY "Users can delete their own PDFs" ON storage.objects
    FOR DELETE TO authenticated
    USING (bucket_id = 'raw_pdfs'
           AND (storage.foldername(name))[1] = (SELECT auth.uid())::text);

--     book_assets: owner (by folder) can write/read/list their own folder.
--     The former "Public Read Access for book_assets" SELECT policy let anyone
--     LIST every user's files through the API. It is not needed for serving:
--     public buckets serve /storage/v1/object/public/book_assets/<path> without
--     a SELECT policy. Nothing in the repo lists or downloads this bucket via
--     the authenticated API today.
DROP POLICY IF EXISTS "Users can upload their own assets" ON storage.objects;
DROP POLICY IF EXISTS "Users can manage their own assets" ON storage.objects;
DROP POLICY IF EXISTS "Public Read Access for book_assets" ON storage.objects;

CREATE POLICY "Users can upload their own assets" ON storage.objects
    FOR INSERT TO authenticated
    WITH CHECK (bucket_id = 'book_assets'
                AND (storage.foldername(name))[1] = (SELECT auth.uid())::text);
CREATE POLICY "Users can manage their own assets" ON storage.objects
    FOR ALL TO authenticated
    USING (bucket_id = 'book_assets'
           AND (storage.foldername(name))[1] = (SELECT auth.uid())::text)
    WITH CHECK (bucket_id = 'book_assets'
                AND (storage.foldername(name))[1] = (SELECT auth.uid())::text);

-- =============================================================================
-- 4. PARSE RATE LIMIT
-- =============================================================================

-- 4a. Request log. No client access at all (RLS on, no policies, no grants);
--     only request_parse() (SECURITY DEFINER) and service_role touch it.
--     book_id is SET NULL on book delete so deleting and re-creating books does
--     not reset the user's daily count.
CREATE TABLE IF NOT EXISTS public.parse_requests (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES auth.users (id) ON DELETE CASCADE,
    book_id uuid REFERENCES public.books (id) ON DELETE SET NULL,
    requested_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_parse_requests_user_time
    ON public.parse_requests (user_id, requested_at DESC);
CREATE INDEX IF NOT EXISTS idx_parse_requests_book_time
    ON public.parse_requests (book_id, requested_at DESC);

ALTER TABLE public.parse_requests ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.parse_requests FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, DELETE ON public.parse_requests TO service_role;

COMMENT ON TABLE public.parse_requests IS
    'Parser dispatch log used by request_parse() for rate limiting. No client access.';

-- 4b. request_parse(book_id): the only way a user can (re)queue a book.
--     Called by the trigger-parser edge function with the caller's JWT, after
--     its own validation/ownership checks and before the GitHub dispatch.
--
--     >>> LIMITS (product decision; change here via a new migration) <<<
--       c_book_cooldown  2 minutes between requests for the same book
--       c_daily_cap      20 requests per user per rolling 24 hours
--
--     Errors use PostgREST "PTxxx" SQLSTATEs so the HTTP status is meaningful:
--       PT401 not authenticated, PT404 book missing / not yours (same response
--       for both to avoid ID probing), PT429 rate limited (one generic message
--       for cooldown and daily cap).
--     Concurrency: a per-user advisory lock serializes the daily-cap check and
--     the book row is locked FOR UPDATE, so parallel calls cannot both pass.
CREATE OR REPLACE FUNCTION public.request_parse(p_book_id uuid)
RETURNS boolean
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    c_book_cooldown constant interval := interval '2 minutes';
    c_daily_cap     constant integer  := 20;
    c_cap_window    constant interval := interval '24 hours';

    v_uid   uuid := auth.uid();
    v_owner uuid;
    v_last  timestamptz;
    v_count integer;
BEGIN
    IF v_uid IS NULL THEN
        RAISE EXCEPTION 'Not authenticated' USING ERRCODE = 'PT401';
    END IF;

    -- Serialize all requests of this user (daily cap spans books).
    PERFORM pg_catalog.pg_advisory_xact_lock(
        pg_catalog.hashtextextended('public.request_parse:' || v_uid::text, 0));

    SELECT b.owner_id INTO v_owner
      FROM public.books b
     WHERE b.id = p_book_id
       FOR UPDATE;
    IF NOT FOUND OR v_owner IS DISTINCT FROM v_uid THEN
        RAISE EXCEPTION 'Not found' USING ERRCODE = 'PT404';
    END IF;

    SELECT max(pr.requested_at) INTO v_last
      FROM public.parse_requests pr
     WHERE pr.book_id = p_book_id;
    IF v_last IS NOT NULL AND v_last > now() - c_book_cooldown THEN
        RAISE EXCEPTION 'Too many requests, try again later' USING ERRCODE = 'PT429';
    END IF;

    SELECT count(*) INTO v_count
      FROM public.parse_requests pr
     WHERE pr.user_id = v_uid
       AND pr.requested_at > now() - c_cap_window;
    IF v_count >= c_daily_cap THEN
        RAISE EXCEPTION 'Too many requests, try again later' USING ERRCODE = 'PT429';
    END IF;

    INSERT INTO public.parse_requests (user_id, book_id) VALUES (v_uid, p_book_id);

    UPDATE public.books
       SET status = 'processing'::public.status_enum,
           error_log = NULL
     WHERE id = p_book_id;

    RETURN true;
END;
$$;

COMMENT ON FUNCTION public.request_parse(uuid) IS
    'Rate-limited (re)queue of a book for parsing: per-book cooldown 2 min, per-user cap 20/24h. '
    'Sets status=processing, error_log=null. Authenticated callers only.';

REVOKE ALL ON FUNCTION public.request_parse(uuid) FROM PUBLIC, anon, service_role;
GRANT EXECUTE ON FUNCTION public.request_parse(uuid) TO authenticated;

-- =============================================================================
-- 5. PROFILES
-- =============================================================================

-- 5a. The old "Users can manage their own profiles" FOR ALL policy let a user
--     set their own plan_level (feature access / billing tier), insert extra
--     rows and delete their profile (which cascades to all their books).
--     Profiles are created by the handle_new_user trigger on auth.users
--     (SECURITY DEFINER, runs as postgres), so clients need no INSERT. Account
--     deletion goes through auth.users (cascade), not a client DELETE.
--     Nothing in admin/, reader/ or scripts/ reads other users' profiles, so
--     there is no public read policy.
DROP POLICY IF EXISTS "Users can manage their own profiles" ON public.profiles;
DROP POLICY IF EXISTS "Owners can view their profile" ON public.profiles;
DROP POLICY IF EXISTS "Owners can update their profile" ON public.profiles;

CREATE POLICY "Owners can view their profile" ON public.profiles
    FOR SELECT TO authenticated
    USING ((SELECT auth.uid()) = id);

CREATE POLICY "Owners can update their profile" ON public.profiles
    FOR UPDATE TO authenticated
    USING ((SELECT auth.uid()) = id)
    WITH CHECK ((SELECT auth.uid()) = id);

-- 5b. Privileges: users can read their own row and update the display fields only.
REVOKE ALL ON public.profiles FROM PUBLIC, anon;
REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON public.profiles FROM authenticated;
GRANT SELECT ON public.profiles TO authenticated;
GRANT UPDATE (full_name, organization_name, avatar_url) ON public.profiles TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.profiles TO service_role;

-- 5c. Guard trigger (defence in depth, same pattern as books): untrusted roles
--     cannot change id, plan_level or created_at, and the editable fields are
--     length-limited. updated_at is overwritten by set_profiles_updated_at,
--     which fires after this trigger (name order).
CREATE OR REPLACE FUNCTION public.profiles_guard_update()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    IF public.is_trusted_writer() THEN
        RETURN NEW;
    END IF;

    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.plan_level IS DISTINCT FROM OLD.plan_level
       OR NEW.created_at IS DISTINCT FROM OLD.created_at
    THEN
        RAISE EXCEPTION 'profiles: only full_name, organization_name and avatar_url can be updated'
            USING ERRCODE = '42501';
    END IF;
    IF length(NEW.full_name) > 200
       OR length(NEW.organization_name) > 200
       OR length(NEW.avatar_url) > 2048
    THEN
        RAISE EXCEPTION 'profiles: value too long' USING ERRCODE = '22001';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS profiles_guard_update ON public.profiles;
CREATE TRIGGER profiles_guard_update
    BEFORE UPDATE ON public.profiles
    FOR EACH ROW EXECUTE FUNCTION public.profiles_guard_update();
