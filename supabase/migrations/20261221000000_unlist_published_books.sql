-- Phase 3 hardening: published books are reachable only through their link.
--
-- public.published_books let anyone (anon) list the slug, title and
-- description of every published book, so "anyone with the link" really
-- meant "anyone". Nothing in the reader or the editor reads the view: the
-- hosted reader uses get_published_book(slug), which answers for one known
-- slug only. Keep the view for service_role (operations, future sitemaps once
-- indexing is allowed) and take it away from the API roles.

REVOKE ALL ON public.published_books FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.published_books TO service_role;

COMMENT ON VIEW public.published_books IS
    'Public columns of published books (frozen copy). service_role only since 20261221000000: '
    'readers reach a book through get_published_book(slug), never by listing.';
