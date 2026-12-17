-- Hidden headings must not reach the public copy through meta.chapters.
--
-- meta.chapters (the reader's table of contents: { title, page }) is derived
-- from heading text at parse time. codex_strip_hidden (20261219000000) drops
-- hidden blocks but kept every chapter, so the text of a heading the owner hid
-- was still published in the frozen manifest and shown in the reader's
-- table of contents.
--
-- Now a chapter is also dropped when its title matches a hidden heading and no
-- visible heading. Titles are compared the way the reader matches chapters to
-- headings (packages/codex-ui/src/layout/sections.ts: "*" removed, trimmed).
-- Chapters that match a visible heading, or no heading at all, are kept as
-- before, so books without hidden headings publish exactly as they did.
--
-- Same signature, volatility and grants as before (service_role only).

CREATE OR REPLACE FUNCTION public.codex_strip_hidden(p_manifest jsonb)
RETURNS jsonb
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
SET search_path = ''
AS $$
    WITH heads AS (
        -- Plain titles of hidden and visible heading blocks.
        SELECT regexp_replace(replace(COALESCE(e.b ->> 'content', ''), '*', ''), '^\s+|\s+$', '', 'g') AS title,
               (e.b -> 'properties' -> 'hidden') IS NOT DISTINCT FROM 'true'::jsonb AS hidden
          FROM jsonb_array_elements(
                   CASE WHEN jsonb_typeof(p_manifest -> 'blocks') = 'array'
                        THEN p_manifest -> 'blocks' ELSE '[]'::jsonb END) AS e(b)
         WHERE e.b ->> 'type' IN ('h1', 'h2', 'h3', 'h4', 'h5', 'h6')
    ),
    stripped AS (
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
        END AS m
    )
    SELECT CASE
        WHEN jsonb_typeof(s.m -> 'meta' -> 'chapters') = 'array'
             AND EXISTS (SELECT 1 FROM heads h WHERE h.hidden) THEN
            jsonb_set(s.m, '{meta,chapters}', COALESCE((
                SELECT jsonb_agg(c.ch ORDER BY c.o)
                  FROM jsonb_array_elements(s.m -> 'meta' -> 'chapters') WITH ORDINALITY AS c(ch, o)
                 WHERE NOT (
                       EXISTS (SELECT 1 FROM heads h
                                WHERE h.hidden
                                  AND h.title = regexp_replace(replace(COALESCE(c.ch ->> 'title', ''), '*', ''),
                                                               '^\s+|\s+$', '', 'g'))
                       AND NOT EXISTS (SELECT 1 FROM heads h
                                        WHERE NOT h.hidden
                                          AND h.title = regexp_replace(replace(COALESCE(c.ch ->> 'title', ''), '*', ''),
                                                                       '^\s+|\s+$', '', 'g')))
            ), '[]'::jsonb))
        ELSE s.m
    END
      FROM stripped s;
$$;

REVOKE ALL ON FUNCTION public.codex_strip_hidden(jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.codex_strip_hidden(jsonb) TO service_role;
