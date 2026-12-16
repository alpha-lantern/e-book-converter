-- Migration: manifest versions, editor saves, private book images (Phase 2)
-- Target: Supabase (PostgreSQL 17) with pg_jsonschema.
-- Spec: docs/phase-2/CONTRACTS.md sections 2 and 3. Notes: docs/phase-2/BACKEND.md.
--
--   1. books            + current_version, status_detail, enhancer_consent;
--                       guards extended; anon loses SELECT (use published_books).
--   2. manifest_versions every parse / edit / revert of a book's manifest.
--   3. validation       codex_manifest_schema() (pg_jsonschema) + section 2 rules.
--   4. RPCs             save_manifest, restore_version (owners), record_parse_version
--                       (service_role, used by scripts/sync_manifest.py).
--   5. codex_manifests  stays the copy of the current version; books columns win
--                       for title / description / author / SEO in both directions.
--   6. storage          private book_images bucket, owner read only.
--   7. published_books  public view; manifests/widgets public policies rewritten.
--   8. realtime         books in supabase_realtime.
--   9. backfill         existing manifests become version 1 (parse, 'p1').
--
-- Errors raised by the RPCs: SQLSTATE P0001, message = error code
-- (not_found | version_conflict | invalid_manifest), DETAIL = human text.
-- Same explicit REVOKE / GRANT style as 20261215000000_security_hardening.sql.

CREATE EXTENSION IF NOT EXISTS pg_jsonschema WITH SCHEMA extensions;

-- =============================================================================
-- 1. BOOKS: new columns and guards
-- =============================================================================

ALTER TABLE public.books
    ADD COLUMN IF NOT EXISTS current_version integer,
    ADD COLUMN IF NOT EXISTS status_detail text,
    ADD COLUMN IF NOT EXISTS enhancer_consent boolean NOT NULL DEFAULT false;

ALTER TABLE public.books DROP CONSTRAINT IF EXISTS books_status_detail_length;
ALTER TABLE public.books ADD CONSTRAINT books_status_detail_length
    CHECK (status_detail IS NULL OR char_length(status_detail) <= 500);

-- Owners may turn the AI enhancer on/off per book (CONTRACTS section 3).
GRANT UPDATE (enhancer_consent) ON public.books TO authenticated;

-- Insert guard: as in the hardening migration, plus the new pipeline columns.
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

-- Update guard: as in the hardening migration, plus current_version / status_detail.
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
       OR NEW.current_version IS DISTINCT FROM OLD.current_version
       OR NEW.status_detail IS DISTINCT FROM OLD.status_detail
    THEN
        RAISE EXCEPTION 'books: only editorial columns can be updated'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END;
$$;

-- request_parse: unchanged limits; additionally clears the previous progress text.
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
           error_log = NULL,
           status_detail = 'Queued'
     WHERE id = p_book_id;

    RETURN true;
END;
$$;

REVOKE ALL ON FUNCTION public.request_parse(uuid) FROM PUBLIC, anon, service_role;
GRANT EXECUTE ON FUNCTION public.request_parse(uuid) TO authenticated;

-- =============================================================================
-- 2. MANIFEST_VERSIONS
-- =============================================================================

-- Concurrency token: every insert and every update takes a new value.
CREATE SEQUENCE IF NOT EXISTS public.manifest_revision_seq AS bigint;

CREATE TABLE IF NOT EXISTS public.manifest_versions (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    book_id        uuid NOT NULL REFERENCES public.books (id) ON DELETE CASCADE,
    version        integer NOT NULL CHECK (version > 0),
    source         text NOT NULL CHECK (source IN ('parse', 'edit', 'revert')),
    base_version   integer NULL,
    asset_prefix   text NOT NULL CHECK (asset_prefix ~ '^p[1-9][0-9]{0,8}$'),
    manifest       jsonb NOT NULL,
    parser_version text NULL,
    revision       bigint NOT NULL DEFAULT nextval('public.manifest_revision_seq'),
    created_by     uuid NULL REFERENCES public.profiles (id) ON DELETE SET NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (book_id, version)
);

ALTER SEQUENCE public.manifest_revision_seq OWNED BY public.manifest_versions.revision;

COMMENT ON TABLE public.manifest_versions IS
    'Every parse/edit/revert of a book manifest. Owners read their own; writes only through '
    'save_manifest / restore_version (owners) and record_parse_version (service_role).';

-- New revision on every update; updated_at = now() unless the writer set it
-- explicitly (trusted roles only, e.g. tests backdating a version).
CREATE OR REPLACE FUNCTION public.manifest_versions_touch()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    NEW.revision := nextval('public.manifest_revision_seq');
    IF NEW.updated_at IS NOT DISTINCT FROM OLD.updated_at THEN
        NEW.updated_at := now();
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS manifest_versions_touch ON public.manifest_versions;
CREATE TRIGGER manifest_versions_touch
    BEFORE UPDATE ON public.manifest_versions
    FOR EACH ROW EXECUTE FUNCTION public.manifest_versions_touch();

ALTER TABLE public.manifest_versions ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Owners can view their manifest versions" ON public.manifest_versions;
CREATE POLICY "Owners can view their manifest versions" ON public.manifest_versions
    FOR SELECT TO authenticated
    USING (EXISTS (
        SELECT 1 FROM public.books b
        WHERE b.id = manifest_versions.book_id
          AND b.owner_id = (SELECT auth.uid())
    ));

REVOKE ALL ON public.manifest_versions FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.manifest_versions TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.manifest_versions TO service_role;

REVOKE ALL ON SEQUENCE public.manifest_revision_seq FROM PUBLIC, anon, authenticated;
GRANT USAGE, SELECT ON SEQUENCE public.manifest_revision_seq TO service_role;

REVOKE ALL ON FUNCTION public.manifest_versions_touch() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.manifest_versions_touch() TO service_role;

-- =============================================================================
-- 3. VALIDATION
-- =============================================================================

-- Generated schema (scripts/gen_types.py) tightened by CONTRACTS section 2.
-- Do not edit by hand: python supabase/scripts/sql_manifest_schema.py prints it,
-- and its --check (engine/tests/test_sql_manifest_schema.py) fails on drift.
CREATE OR REPLACE FUNCTION public.codex_manifest_schema()
RETURNS json
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
SET search_path = ''
AS $fn$
SELECT $codex_schema$
{
  "$defs": {
    "CodexBBox": {
      "description": "Represents a bounding box with coordinates (x0, y0, x1, y1).",
      "properties": {
        "x0": {
          "title": "X0",
          "type": "number"
        },
        "y0": {
          "title": "Y0",
          "type": "number"
        },
        "x1": {
          "title": "X1",
          "type": "number"
        },
        "y1": {
          "title": "Y1",
          "type": "number"
        }
      },
      "required": [
        "x0",
        "y0",
        "x1",
        "y1"
      ],
      "title": "CodexBBox",
      "type": "object"
    },
    "CodexBlock": {
      "description": "A block of content in a codex.\n\nThe optional fields below are only meaningful for some block types and are\nomitted from serialized output when unset, so text-only manifests stay\ncompact and unchanged.",
      "properties": {
        "id": {
          "title": "Id",
          "type": "string",
          "pattern": "^[A-Za-z0-9_-]{1,64}$"
        },
        "type": {
          "$ref": "#/$defs/CodexBlockType"
        },
        "content": {
          "title": "Content",
          "type": "string",
          "maxLength": 20000
        },
        "page": {
          "default": 1,
          "title": "Page",
          "type": "integer"
        },
        "style": {
          "$ref": "#/$defs/CodexStyle"
        },
        "bbox": {
          "$ref": "#/$defs/CodexBBox"
        },
        "level": {
          "anyOf": [
            {
              "enum": [
                1,
                2,
                3,
                4,
                5,
                6
              ],
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Level"
        },
        "src": {
          "anyOf": [
            {
              "type": "string",
              "pattern": "^assets/[A-Za-z0-9_-]{1,64}\\.(webp|png|jpg|jpeg)$"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Src"
        },
        "alt": {
          "anyOf": [
            {
              "type": "string",
              "maxLength": 500
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Alt"
        },
        "aspect_ratio": {
          "anyOf": [
            {
              "exclusiveMinimum": 0,
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Aspect Ratio"
        },
        "properties": {
          "anyOf": [
            {
              "additionalProperties": true,
              "type": "object",
              "properties": {
                "hidden": {
                  "type": "boolean"
                }
              }
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Properties"
        },
        "list": {
          "anyOf": [
            {
              "$ref": "#/$defs/CodexListInfo"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        }
      },
      "required": [
        "type",
        "content",
        "bbox",
        "id"
      ],
      "title": "CodexBlock",
      "type": "object",
      "allOf": [
        {
          "if": {
            "properties": {
              "type": {
                "const": "widget"
              }
            },
            "required": [
              "type"
            ]
          },
          "then": {
            "required": [
              "properties"
            ],
            "properties": {
              "content": {
                "const": ""
              },
              "properties": {
                "type": "object",
                "required": [
                  "kind",
                  "video_id"
                ],
                "additionalProperties": false,
                "properties": {
                  "kind": {
                    "const": "youtube"
                  },
                  "video_id": {
                    "type": "string",
                    "pattern": "^[A-Za-z0-9_-]{11}$"
                  },
                  "title": {
                    "type": "string",
                    "maxLength": 200
                  },
                  "hidden": {
                    "type": "boolean"
                  }
                }
              }
            }
          }
        }
      ]
    },
    "CodexBlockType": {
      "description": "Enum for the different types of blocks in a codex.",
      "enum": [
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "p",
        "image",
        "widget",
        "li",
        "caption"
      ],
      "title": "CodexBlockType",
      "type": "string"
    },
    "CodexChapter": {
      "description": "Represents a chapter in the table of contents.",
      "properties": {
        "title": {
          "title": "Title",
          "type": "string"
        },
        "page": {
          "title": "Page",
          "type": "integer"
        }
      },
      "required": [
        "title",
        "page"
      ],
      "title": "CodexChapter",
      "type": "object"
    },
    "CodexListInfo": {
      "description": "List membership of an `li` block.\n\nConsecutive `li` blocks with the same `list_id` form one list; `depth`\nnests items (0 = top level). The printed marker is not stored: the reader\nrenders native <ul>/<ol> markers.",
      "properties": {
        "ordered": {
          "title": "Ordered",
          "type": "boolean"
        },
        "list_id": {
          "minimum": 0,
          "title": "List Id",
          "type": "integer"
        },
        "depth": {
          "default": 0,
          "maximum": 8,
          "minimum": 0,
          "title": "Depth",
          "type": "integer"
        }
      },
      "required": [
        "ordered",
        "list_id"
      ],
      "title": "CodexListInfo",
      "type": "object"
    },
    "CodexMeta": {
      "description": "Metadata for a codex document.",
      "properties": {
        "title": {
          "title": "Title",
          "type": "string"
        },
        "author": {
          "title": "Author",
          "type": "string"
        },
        "description": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Description"
        },
        "base_size": {
          "title": "Base Size",
          "type": "number"
        },
        "chapters": {
          "items": {
            "$ref": "#/$defs/CodexChapter"
          },
          "title": "Chapters",
          "type": "array"
        },
        "seo": {
          "$ref": "#/$defs/CodexSEO"
        },
        "warnings": {
          "items": {
            "type": "string"
          },
          "title": "Warnings",
          "type": "array"
        }
      },
      "required": [
        "title",
        "author",
        "base_size"
      ],
      "title": "CodexMeta",
      "type": "object"
    },
    "CodexSEO": {
      "description": "Crawler-specific metadata for SEO optimization.",
      "properties": {
        "title": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Title"
        },
        "description": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Description"
        },
        "keywords": {
          "items": {
            "type": "string"
          },
          "title": "Keywords",
          "type": "array"
        },
        "canonical_url": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Canonical Url"
        },
        "og_image": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Og Image"
        }
      },
      "title": "CodexSEO",
      "type": "object"
    },
    "CodexStyle": {
      "description": "Specialized model for CSS-like block styles to reduce memory overhead.",
      "properties": {
        "font_size": {
          "anyOf": [
            {
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Font Size"
        },
        "font_weight": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Font Weight"
        },
        "line_height": {
          "anyOf": [
            {
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Line Height"
        },
        "color": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Color"
        },
        "text_align": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Text Align"
        },
        "margin_top": {
          "anyOf": [
            {
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Margin Top"
        },
        "margin_bottom": {
          "anyOf": [
            {
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Margin Bottom"
        },
        "font_family": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Font Family"
        },
        "text_decoration": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Text Decoration"
        },
        "font_style": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Font Style"
        }
      },
      "title": "CodexStyle",
      "type": "object"
    }
  },
  "description": "The root container for a codex document.",
  "properties": {
    "version": {
      "title": "Version",
      "type": "string"
    },
    "meta": {
      "$ref": "#/$defs/CodexMeta"
    },
    "blocks": {
      "items": {
        "$ref": "#/$defs/CodexBlock"
      },
      "title": "Blocks",
      "type": "array",
      "maxItems": 20000
    },
    "assets": {
      "additionalProperties": true,
      "title": "Assets",
      "type": "object"
    }
  },
  "required": [
    "meta"
  ],
  "title": "CodexManifest",
  "type": "object"
}
$codex_schema$::json;
$fn$;

-- Returns NULL when the manifest is acceptable for save_manifest, otherwise a
-- short, user-presentable reason (used as the DETAIL of invalid_manifest).
-- Explicit checks first (precise messages), then the JSON Schema check.
CREATE OR REPLACE FUNCTION public.codex_manifest_problem(p_manifest jsonb)
RETURNS text
LANGUAGE plpgsql
STABLE
SET search_path = ''
AS $$
DECLARE
    c_max_bytes   constant integer := 5 * 1024 * 1024;
    c_max_blocks  constant integer := 20000;
    c_max_content constant integer := 20000;
    c_id_re       constant text := '^[A-Za-z0-9_-]{1,64}$';
    c_src_re      constant text := '^assets/[A-Za-z0-9_-]{1,64}\.(webp|png|jpg|jpeg)$';
    c_video_re    constant text := '^[A-Za-z0-9_-]{11}$';
    c_link_re     constant text := '\[[^]]*\]\(([^)]*)\)';
    v_blocks jsonb;
    v_problem text;
    v_errors text[];
BEGIN
    IF p_manifest IS NULL OR jsonb_typeof(p_manifest) <> 'object' THEN
        RETURN 'The manifest must be a JSON object.';
    END IF;
    IF octet_length(p_manifest::text) > c_max_bytes THEN
        RETURN 'The manifest is larger than 5 MB.';
    END IF;

    v_blocks := p_manifest -> 'blocks';
    IF v_blocks IS NOT NULL THEN
        IF jsonb_typeof(v_blocks) <> 'array' THEN
            RETURN 'blocks must be an array.';
        END IF;
        IF jsonb_array_length(v_blocks) > c_max_blocks THEN
            RETURN format('The manifest has more than %s blocks.', c_max_blocks);
        END IF;

        -- Per-block rules; report the first offending block (1-based).
        SELECT format('Block %s: %s', e.o, CASE
                 WHEN jsonb_typeof(e.b) IS DISTINCT FROM 'object'
                     THEN 'must be an object.'
                 WHEN jsonb_typeof(e.b -> 'id') IS DISTINCT FROM 'string'
                      OR (e.b ->> 'id') !~ c_id_re
                     THEN 'id is missing or invalid (1-64 chars of A-Z a-z 0-9 _ -).'
                 WHEN jsonb_typeof(e.b -> 'content') = 'string'
                      AND char_length(e.b ->> 'content') > c_max_content
                     THEN format('content is longer than %s characters.', c_max_content)
                 WHEN e.b ? 'src' AND jsonb_typeof(e.b -> 'src') <> 'null'
                      AND (jsonb_typeof(e.b -> 'src') <> 'string' OR (e.b ->> 'src') !~ c_src_re)
                     THEN 'image src must be assets/<id>.<webp|png|jpg|jpeg>.'
                 WHEN jsonb_typeof(e.b -> 'alt') = 'string'
                      AND char_length(e.b ->> 'alt') > 500
                     THEN 'alt text is longer than 500 characters.'
                 WHEN jsonb_typeof(e.b -> 'properties') = 'object'
                      AND (e.b -> 'properties') ? 'hidden'
                      AND jsonb_typeof(e.b -> 'properties' -> 'hidden') <> 'boolean'
                     THEN 'properties.hidden must be true or false.'
                 WHEN e.b ->> 'type' = 'widget' AND (
                          (e.b ->> 'content') IS DISTINCT FROM ''
                          OR jsonb_typeof(e.b -> 'properties') IS DISTINCT FROM 'object'
                          OR (e.b -> 'properties' ->> 'kind') IS DISTINCT FROM 'youtube'
                          OR jsonb_typeof(e.b -> 'properties' -> 'video_id') IS DISTINCT FROM 'string'
                          OR (e.b -> 'properties' ->> 'video_id') !~ c_video_re
                          OR ((e.b -> 'properties') ? 'title' AND (
                                jsonb_typeof(e.b -> 'properties' -> 'title') <> 'string'
                                OR char_length(e.b -> 'properties' ->> 'title') > 200))
                          OR (CASE WHEN jsonb_typeof(e.b -> 'properties') = 'object'
                                   THEN EXISTS (SELECT 1 FROM jsonb_object_keys(e.b -> 'properties') k
                                                WHERE k NOT IN ('kind', 'video_id', 'title', 'hidden'))
                                   ELSE false END))
                     THEN 'only YouTube widgets are supported (kind "youtube", an 11-character video_id, optional title up to 200 characters, empty content).'
                 WHEN jsonb_typeof(e.b -> 'content') = 'string'
                      AND strpos(e.b ->> 'content', '](') > 0
                      AND EXISTS (
                          SELECT 1
                            FROM regexp_matches(e.b ->> 'content', c_link_re, 'g') AS m(g)
                           WHERE char_length(m.g[1]) > 2000
                              OR m.g[1] ~ '[[:space:]<>"]'
                              OR m.g[1] !~* '^(https?|mailto):.')
                     THEN 'links must use https:, http: or mailto: (at most 2000 characters, no spaces or <>" characters).'
               END)
          INTO v_problem
          FROM jsonb_array_elements(v_blocks) WITH ORDINALITY AS e(b, o)
         WHERE jsonb_typeof(e.b) IS DISTINCT FROM 'object'
            OR jsonb_typeof(e.b -> 'id') IS DISTINCT FROM 'string'
            OR (e.b ->> 'id') !~ c_id_re
            OR (jsonb_typeof(e.b -> 'content') = 'string' AND char_length(e.b ->> 'content') > c_max_content)
            OR (e.b ? 'src' AND jsonb_typeof(e.b -> 'src') <> 'null'
                AND (jsonb_typeof(e.b -> 'src') <> 'string' OR (e.b ->> 'src') !~ c_src_re))
            OR (jsonb_typeof(e.b -> 'alt') = 'string' AND char_length(e.b ->> 'alt') > 500)
            OR (jsonb_typeof(e.b -> 'properties') = 'object'
                AND (e.b -> 'properties') ? 'hidden'
                AND jsonb_typeof(e.b -> 'properties' -> 'hidden') <> 'boolean')
            OR (e.b ->> 'type' = 'widget' AND (
                    (e.b ->> 'content') IS DISTINCT FROM ''
                    OR jsonb_typeof(e.b -> 'properties') IS DISTINCT FROM 'object'
                    OR (e.b -> 'properties' ->> 'kind') IS DISTINCT FROM 'youtube'
                    OR jsonb_typeof(e.b -> 'properties' -> 'video_id') IS DISTINCT FROM 'string'
                    OR (e.b -> 'properties' ->> 'video_id') !~ c_video_re
                    OR ((e.b -> 'properties') ? 'title' AND (
                          jsonb_typeof(e.b -> 'properties' -> 'title') <> 'string'
                          OR char_length(e.b -> 'properties' ->> 'title') > 200))
                    OR (CASE WHEN jsonb_typeof(e.b -> 'properties') = 'object'
                             THEN EXISTS (SELECT 1 FROM jsonb_object_keys(e.b -> 'properties') k
                                          WHERE k NOT IN ('kind', 'video_id', 'title', 'hidden'))
                             ELSE false END)))
            OR (jsonb_typeof(e.b -> 'content') = 'string'
                AND strpos(e.b ->> 'content', '](') > 0
                AND EXISTS (
                    SELECT 1
                      FROM regexp_matches(e.b ->> 'content', c_link_re, 'g') AS m(g)
                     WHERE char_length(m.g[1]) > 2000
                        OR m.g[1] ~ '[[:space:]<>"]'
                        OR m.g[1] !~* '^(https?|mailto):.'))
         ORDER BY e.o
         LIMIT 1;
        IF v_problem IS NOT NULL THEN
            RETURN v_problem;
        END IF;

        SELECT format('Block id "%s" is used more than once.', d.id)
          INTO v_problem
          FROM (SELECT e.b ->> 'id' AS id
                  FROM jsonb_array_elements(v_blocks) AS e(b)
                 GROUP BY 1
                HAVING count(*) > 1
                 LIMIT 1) d;
        IF v_problem IS NOT NULL THEN
            RETURN v_problem;
        END IF;
    END IF;

    IF NOT extensions.jsonb_matches_schema(public.codex_manifest_schema(), p_manifest) THEN
        -- Newer pg_jsonschema versions can say why; use it when installed.
        IF to_regprocedure('extensions.jsonschema_validation_errors(json, json)') IS NOT NULL THEN
            BEGIN
                EXECUTE 'SELECT extensions.jsonschema_validation_errors($1, $2::json)'
                   INTO v_errors
                  USING public.codex_manifest_schema(), p_manifest;
            EXCEPTION WHEN OTHERS THEN
                v_errors := NULL;
            END;
        END IF;
        RETURN 'The manifest does not match the Codex schema'
            || COALESCE(': ' || left(v_errors[1], 300), '.');
    END IF;
    RETURN NULL;
END;
$$;

-- "books columns win": title / description / author / SEO in a manifest always
-- come from the books row. Applied by the RPCs when they store a manifest and
-- by the hybrid-sync trigger when those columns change. canonical_url and
-- og_image are kept from the manifest. author falls back to the manifest's
-- (meta.author is a required string in the schema).
CREATE OR REPLACE FUNCTION public.codex_merge_book_meta(p_manifest jsonb, p_book public.books)
RETURNS jsonb
LANGUAGE sql
STABLE
SET search_path = ''
AS $$
    SELECT p_manifest || jsonb_build_object(
        'meta', COALESCE(p_manifest -> 'meta', '{}'::jsonb) || jsonb_build_object(
            'title', (p_book).title,
            'description', (p_book).description,
            'author', COALESCE((p_book).author, p_manifest -> 'meta' ->> 'author', ''),
            'seo', jsonb_build_object(
                'title', COALESCE((p_book).seo_title, (p_book).title),
                'description', COALESCE((p_book).seo_description, (p_book).description),
                'keywords', to_jsonb(COALESCE((p_book).seo_tags, '{}'::text[])),
                'canonical_url', p_manifest -> 'meta' -> 'seo' -> 'canonical_url',
                'og_image', p_manifest -> 'meta' -> 'seo' -> 'og_image'
            )
        )
    );
$$;

-- Hybrid-sync trigger (20260223000001) now uses the shared rule. It still only
-- touches codex_manifests (the public copy): changing a title must not bump the
-- current version's revision, or the editor's next autosave would conflict.
CREATE OR REPLACE FUNCTION public.sync_books_to_manifest()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    UPDATE public.codex_manifests cm
       SET manifest_data = public.codex_merge_book_meta(cm.manifest_data, NEW)
                           || jsonb_build_object('last_updated', to_jsonb(now()::text))
     WHERE cm.book_id = NEW.id;
    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION public.codex_manifest_schema() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.codex_manifest_problem(jsonb) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.codex_merge_book_meta(jsonb, public.books) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.codex_manifest_schema() TO service_role;
GRANT EXECUTE ON FUNCTION public.codex_manifest_problem(jsonb) TO service_role;
GRANT EXECUTE ON FUNCTION public.codex_merge_book_meta(jsonb, public.books) TO service_role;

-- =============================================================================
-- 4. RPCs
-- =============================================================================

-- Shared tail of every write: keep the newest 20 edit/revert versions (parse
-- versions are never pruned, the current version never) and refresh the
-- codex_manifests copy.
CREATE OR REPLACE FUNCTION public.codex_after_version_write(p_book_id uuid)
RETURNS void
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
    c_keep constant integer := 20;
    v_current integer;
BEGIN
    SELECT b.current_version INTO v_current FROM public.books b WHERE b.id = p_book_id;

    DELETE FROM public.manifest_versions mv
     WHERE mv.book_id = p_book_id
       AND mv.source IN ('edit', 'revert')
       AND mv.version IS DISTINCT FROM v_current
       AND mv.version NOT IN (
            SELECT k.version FROM public.manifest_versions k
             WHERE k.book_id = p_book_id AND k.source IN ('edit', 'revert')
             ORDER BY k.version DESC
             LIMIT c_keep);

    INSERT INTO public.codex_manifests AS cm (book_id, manifest_data, parser_version, last_updated)
    SELECT mv.book_id, mv.manifest, mv.parser_version, now()
      FROM public.manifest_versions mv
     WHERE mv.book_id = p_book_id AND mv.version = v_current
    ON CONFLICT (book_id) DO UPDATE
       SET manifest_data = EXCLUDED.manifest_data,
           parser_version = EXCLUDED.parser_version,
           last_updated = EXCLUDED.last_updated;
END;
$$;

REVOKE ALL ON FUNCTION public.codex_after_version_write(uuid) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.codex_after_version_write(uuid) TO service_role;

-- save_manifest: the editor's only write path (CONTRACTS section 3).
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

-- restore_version: copy an old version into a new 'revert' version.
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

-- record_parse_version: the parser's atomic commit (scripts/sync_manifest.py).
-- The parser uploads images to book_images/<owner>/<book>/p<p_version>/ first,
-- then calls this with that p_version; if someone else took the number in the
-- meantime it gets version_conflict and retries with the next number.
-- Parser output is validated by the CodexManifest model before this call; the
-- editor rules (section 2) apply to save_manifest only.
CREATE OR REPLACE FUNCTION public.record_parse_version(
    p_book_id uuid, p_version integer, p_manifest jsonb, p_parser_version text)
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

    INSERT INTO public.manifest_versions AS mv
           (book_id, version, source, base_version, asset_prefix, manifest, parser_version, created_by)
    VALUES (p_book_id, v_next, 'parse', NULL, 'p' || v_next,
            public.codex_merge_book_meta(p_manifest, v_book), p_parser_version, NULL)
    RETURNING mv.revision INTO v_revision;

    UPDATE public.books b
       SET current_version = v_next,
           status = 'completed'::public.status_enum,
           error_log = NULL,
           status_detail = NULL
     WHERE b.id = p_book_id;

    PERFORM public.codex_after_version_write(p_book_id);
    RETURN QUERY SELECT v_next, v_revision;
END;
$$;

REVOKE ALL ON FUNCTION public.save_manifest(uuid, bigint, jsonb) FROM PUBLIC, anon, service_role;
REVOKE ALL ON FUNCTION public.restore_version(uuid, integer, bigint) FROM PUBLIC, anon, service_role;
GRANT EXECUTE ON FUNCTION public.save_manifest(uuid, bigint, jsonb) TO authenticated;
GRANT EXECUTE ON FUNCTION public.restore_version(uuid, integer, bigint) TO authenticated;

REVOKE ALL ON FUNCTION public.record_parse_version(uuid, integer, jsonb, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.record_parse_version(uuid, integer, jsonb, text) TO service_role;

-- =============================================================================
-- 6. STORAGE: private book_images bucket
-- =============================================================================

INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES ('book_images', 'book_images', false, 10485760, ARRAY['image/webp', 'image/png', 'image/jpeg'])
ON CONFLICT (id) DO UPDATE
   SET public = false,
       file_size_limit = EXCLUDED.file_size_limit,
       allowed_mime_types = EXCLUDED.allowed_mime_types;

-- Owners read (and createSignedUrls) under their own <owner_id>/ folder. No
-- INSERT/UPDATE/DELETE policy: only service_role (the parser) writes.
DROP POLICY IF EXISTS "Owners can read their book images" ON storage.objects;
CREATE POLICY "Owners can read their book images" ON storage.objects
    FOR SELECT TO authenticated
    USING (bucket_id = 'book_images'
           AND (storage.foldername(name))[1] = (SELECT auth.uid())::text);

-- =============================================================================
-- 7. PUBLIC READS: published_books view, anon off books
-- =============================================================================

-- Used by the public policies below: anon no longer has SELECT on books, so a
-- policy subquery on books would fail with "permission denied" for anon.
CREATE OR REPLACE FUNCTION public.book_is_published(p_book_id uuid)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT EXISTS (SELECT 1 FROM public.books b
                    WHERE b.id = p_book_id AND b.is_published IS TRUE);
$$;

REVOKE ALL ON FUNCTION public.book_is_published(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.book_is_published(uuid) TO anon, authenticated, service_role;

DROP POLICY IF EXISTS "Public can view manifests for published books" ON public.codex_manifests;
CREATE POLICY "Public can view manifests for published books" ON public.codex_manifests
    FOR SELECT TO anon, authenticated
    USING (public.book_is_published(book_id));

DROP POLICY IF EXISTS "Public can view widgets for published books" ON public.widgets;
CREATE POLICY "Public can view widgets for published books" ON public.widgets
    FOR SELECT TO anon, authenticated
    USING (public.book_is_published(book_id));

-- Only public columns of published books. Runs with the view owner's rights
-- (security_invoker off) on purpose: anon has no SELECT on books.
CREATE OR REPLACE VIEW public.published_books
WITH (security_invoker = false) AS
    SELECT b.id, b.slug, b.title, b.description, b.author,
           b.seo_title, b.seo_description, b.seo_tags, b.updated_at
      FROM public.books b
     WHERE b.is_published IS TRUE;

REVOKE ALL ON public.published_books FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.published_books TO anon, authenticated, service_role;

REVOKE SELECT ON public.books FROM anon;

-- =============================================================================
-- 8. REALTIME
-- =============================================================================

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_publication WHERE pubname = 'supabase_realtime')
       AND NOT EXISTS (SELECT 1 FROM pg_publication_tables
                        WHERE pubname = 'supabase_realtime'
                          AND schemaname = 'public' AND tablename = 'books')
    THEN
        ALTER PUBLICATION supabase_realtime ADD TABLE public.books;
    END IF;
END $$;

-- =============================================================================
-- 9. BACKFILL: existing manifests become version 1
-- =============================================================================
-- Image srcs that are this book's public book_assets URLs are rewritten to
-- "assets/<name>"; the files are copied to book_images/<owner>/<book>/p1/ by
-- supabase/scripts/backfill_book_images.py (owner runs it, see BACKEND.md).
-- Other srcs are left untouched and the books are listed in a NOTICE: the
-- editor cannot save them until the image block is fixed or the book re-parsed.
DO $$
DECLARE
    r record;
    v_manifest jsonb;
    v_pattern text;
    v_unmatched text[] := '{}';
BEGIN
    FOR r IN
        SELECT cm.book_id, cm.manifest_data, cm.parser_version, cm.last_updated, b.owner_id
          FROM public.codex_manifests cm
          JOIN public.books b ON b.id = cm.book_id
         WHERE NOT EXISTS (SELECT 1 FROM public.manifest_versions mv WHERE mv.book_id = cm.book_id)
    LOOP
        v_manifest := r.manifest_data;
        v_pattern := '^https?://[^/?#]+/storage/v1/object/public/book_assets/'
                     || r.owner_id::text || '/' || r.book_id::text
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
            IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_manifest -> 'blocks') AS e(b)
                        WHERE jsonb_typeof(e.b -> 'src') = 'string'
                          AND (e.b ->> 'src') !~ '^assets/[A-Za-z0-9_-]{1,64}\.(webp|png|jpg|jpeg)$') THEN
                v_unmatched := v_unmatched || r.book_id::text;
            END IF;
        END IF;

        INSERT INTO public.manifest_versions
               (book_id, version, source, base_version, asset_prefix, manifest, parser_version,
                created_by, created_at, updated_at)
        VALUES (r.book_id, 1, 'parse', NULL, 'p1', v_manifest, r.parser_version,
                NULL, COALESCE(r.last_updated, now()), COALESCE(r.last_updated, now()));
        UPDATE public.codex_manifests SET manifest_data = v_manifest WHERE book_id = r.book_id;
        UPDATE public.books SET current_version = 1 WHERE id = r.book_id;
    END LOOP;

    IF cardinality(v_unmatched) > 0 THEN
        RAISE NOTICE 'manifest_versions backfill: books with image srcs that were not rewritten: %',
            array_to_string(v_unmatched, ', ');
    END IF;
END $$;
