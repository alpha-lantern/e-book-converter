-- Migration: Phase 2 follow-ups
--   1. Owners may DELETE their own objects in the private book_images bucket
--      (the editor removes <owner>/<book>/ images through the Storage API
--      before deleting a book). Still no INSERT/UPDATE policy: only
--      service_role (the parser) writes.
--   2. The manifest_versions backfill of 20261216000000 moves into
--      private.backfill_manifest_versions() so it can be tested on real rows
--      (supabase/tests/database/book_images_and_backfill.test.sql). It is
--      idempotent; calling it here is a no-op where 20261216000000 already
--      backfilled everything.

-- =============================================================================
-- 1. book_images: owner delete
-- =============================================================================

DROP POLICY IF EXISTS "Owners can delete their book images" ON storage.objects;
CREATE POLICY "Owners can delete their book images" ON storage.objects
    FOR DELETE TO authenticated
    USING (bucket_id = 'book_images'
           AND (storage.foldername(name))[1] = (SELECT auth.uid())::text);

-- =============================================================================
-- 2. Backfill as a function
-- =============================================================================

-- Not exposed through the API: PostgREST only serves the public schema, and
-- no client role gets USAGE here.
CREATE SCHEMA IF NOT EXISTS private;
REVOKE ALL ON SCHEMA private FROM PUBLIC, anon, authenticated, service_role;

-- For every codex_manifests row whose book has no manifest version yet:
--   * image srcs that are this book's own public book_assets URLs
--     (.../storage/v1/object/public/book_assets/<owner>/<book>/assets/<name>.webp)
--     become "assets/<name>.webp"; other srcs are left untouched;
--   * version 1 is inserted (source 'parse', asset_prefix 'p1', created_at =
--     the manifest's last_updated), codex_manifests gets the rewritten copy and
--     books.current_version = 1.
-- Returns one row per backfilled book; unmatched_srcs = true when an image src
-- still is not "assets/<id>.<ext>" (also listed in a NOTICE). Books that
-- already have a version are skipped, so a second call returns no rows.
CREATE OR REPLACE FUNCTION private.backfill_manifest_versions()
RETURNS TABLE (book_id uuid, unmatched_srcs boolean)
LANGUAGE plpgsql
SET search_path = ''
AS $$
#variable_conflict use_column
DECLARE
    r record;
    v_manifest jsonb;
    v_pattern text;
    v_unmatched boolean;
    v_unmatched_ids text[] := '{}';
BEGIN
    FOR r IN
        SELECT cm.book_id AS id, cm.manifest_data, cm.parser_version, cm.last_updated, b.owner_id
          FROM public.codex_manifests cm
          JOIN public.books b ON b.id = cm.book_id
         WHERE NOT EXISTS (SELECT 1 FROM public.manifest_versions mv WHERE mv.book_id = cm.book_id)
         ORDER BY cm.book_id
           FOR UPDATE OF b
    LOOP
        v_manifest := r.manifest_data;
        v_unmatched := false;
        v_pattern := '^https?://[^/?#]+/storage/v1/object/public/book_assets/'
                     || r.owner_id::text || '/' || r.id::text
                     || '/assets/([A-Za-z0-9][A-Za-z0-9_-]{0,63}\.webp)$';
        IF jsonb_typeof(v_manifest -> 'blocks') = 'array' THEN
            v_manifest := jsonb_set(v_manifest, '{blocks}', (
                SELECT COALESCE(jsonb_agg(
                         CASE WHEN jsonb_typeof(e.b -> 'src') = 'string' AND (e.b ->> 'src') ~ v_pattern
                              THEN jsonb_set(e.b, '{src}',
                                             to_jsonb('assets/' || substring(e.b ->> 'src' FROM v_pattern)))
                              ELSE e.b END
                         ORDER BY e.o), '[]'::jsonb)
                  FROM jsonb_array_elements(v_manifest -> 'blocks') WITH ORDINALITY AS e(b, o)));
            v_unmatched := EXISTS (
                SELECT 1 FROM jsonb_array_elements(v_manifest -> 'blocks') AS e(b)
                 WHERE jsonb_typeof(e.b -> 'src') = 'string'
                   AND (e.b ->> 'src') !~ '^assets/[A-Za-z0-9_-]{1,64}\.(webp|png|jpg|jpeg)$');
        END IF;

        INSERT INTO public.manifest_versions
               (book_id, version, source, base_version, asset_prefix, manifest, parser_version,
                created_by, created_at, updated_at)
        VALUES (r.id, 1, 'parse', NULL, 'p1', v_manifest, r.parser_version,
                NULL, COALESCE(r.last_updated, now()), COALESCE(r.last_updated, now()));
        UPDATE public.codex_manifests cm SET manifest_data = v_manifest WHERE cm.book_id = r.id;
        UPDATE public.books b SET current_version = 1 WHERE b.id = r.id;

        IF v_unmatched THEN
            v_unmatched_ids := v_unmatched_ids || r.id::text;
        END IF;
        book_id := r.id;
        unmatched_srcs := v_unmatched;
        RETURN NEXT;
    END LOOP;

    IF cardinality(v_unmatched_ids) > 0 THEN
        RAISE NOTICE 'manifest_versions backfill: books with image srcs that were not rewritten: %',
            array_to_string(v_unmatched_ids, ', ');
    END IF;
END;
$$;

REVOKE ALL ON FUNCTION private.backfill_manifest_versions() FROM PUBLIC, anon, authenticated, service_role;

SELECT count(*) AS backfilled_books FROM private.backfill_manifest_versions();
