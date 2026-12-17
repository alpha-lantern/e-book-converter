-- pgTAP tests for supabase/migrations/20261220000000_strip_hidden_chapters.sql:
-- a hidden heading's title is removed from meta.chapters of the frozen copy.
-- Run locally with: supabase test db

BEGIN;
CREATE EXTENSION IF NOT EXISTS pgtap WITH SCHEMA extensions;

SELECT plan(6);

SELECT is(
    public.codex_strip_hidden(jsonb_build_object(
        'version', '1.0',
        'meta', jsonb_build_object('title', 'T', 'chapters', jsonb_build_array(
            jsonb_build_object('title', 'Open chapter', 'page', 1),
            jsonb_build_object('title', 'Secret chapter', 'page', 2),
            jsonb_build_object('title', 'Unmatched chapter', 'page', 3))),
        'blocks', jsonb_build_array(
            jsonb_build_object('id', 'h1', 'type', 'h1', 'content', 'Open chapter'),
            jsonb_build_object('id', 'h2', 'type', 'h2', 'content', '**Secret chapter** ',
                               'properties', jsonb_build_object('hidden', true)),
            jsonb_build_object('id', 'p1', 'type', 'p', 'content', 'Body')))) -> 'meta' -> 'chapters',
    jsonb_build_array(
        jsonb_build_object('title', 'Open chapter', 'page', 1),
        jsonb_build_object('title', 'Unmatched chapter', 'page', 3)),
    'a chapter matching only a hidden heading is dropped; others are kept in order');

SELECT is(
    jsonb_array_length(public.codex_strip_hidden(jsonb_build_object(
        'version', '1.0',
        'meta', jsonb_build_object('title', 'T', 'chapters', jsonb_build_array(
            jsonb_build_object('title', 'Twice', 'page', 1))),
        'blocks', jsonb_build_array(
            jsonb_build_object('id', 'a', 'type', 'h1', 'content', 'Twice',
                               'properties', jsonb_build_object('hidden', true)),
            jsonb_build_object('id', 'b', 'type', 'h1', 'content', 'Twice')))) -> 'meta' -> 'chapters'),
    1,
    'a chapter that also matches a visible heading is kept');

SELECT is(
    public.codex_strip_hidden(jsonb_build_object(
        'version', '1.0',
        'meta', jsonb_build_object('title', 'T', 'chapters', jsonb_build_array(
            jsonb_build_object('title', 'Only', 'page', 1))),
        'blocks', jsonb_build_array(
            jsonb_build_object('id', 'a', 'type', 'h1', 'content', 'Only',
                               'properties', jsonb_build_object('hidden', true))))) -> 'meta' -> 'chapters',
    '[]'::jsonb,
    'all chapters hidden gives an empty array, not null');

SELECT is(
    public.codex_strip_hidden(jsonb_build_object(
        'version', '1.0',
        'meta', jsonb_build_object('title', 'T', 'chapters', jsonb_build_array(
            jsonb_build_object('title', 'Kept', 'page', 1))),
        'blocks', jsonb_build_array(
            jsonb_build_object('id', 'a', 'type', 'p', 'content', 'Kept',
                               'properties', jsonb_build_object('hidden', true))))) -> 'meta' -> 'chapters',
    jsonb_build_array(jsonb_build_object('title', 'Kept', 'page', 1)),
    'hidden non-heading blocks do not remove chapters');

SELECT is(
    public.codex_strip_hidden('{"version": "1.0", "meta": {"title": "T"}, "blocks": [{"id": "a", "type": "h1", "content": "X", "properties": {"hidden": true}}]}'::jsonb),
    '{"version": "1.0", "meta": {"title": "T"}, "blocks": []}'::jsonb,
    'a manifest without chapters is only stripped of hidden blocks');

SELECT ok(NOT has_function_privilege('anon', 'public.codex_strip_hidden(jsonb)', 'EXECUTE')
          AND NOT has_function_privilege('authenticated', 'public.codex_strip_hidden(jsonb)', 'EXECUTE'),
          'codex_strip_hidden stays service_role only');

SELECT * FROM finish();
ROLLBACK;
