// /b/<slug>/manifest.webmanifest (hosted target only; injected by astro.config.mjs).
import type { APIRoute } from 'astro';
import { ERROR_CACHE_CONTROL, PUBLIC_CACHE_CONTROL, lookupPublishedBook } from '../server/bookRequest';
import { buildWebManifest } from '../server/webManifest';

export const prerender = false;

export const GET: APIRoute = async ({ params }) => {
  const result = await lookupPublishedBook(params.slug);
  if (result.kind !== 'ok') {
    return new Response(result.kind === 'not-found' ? 'Not found' : 'Unavailable', {
      status: result.kind === 'not-found' ? 404 : 503,
      headers: {
        'Content-Type': 'text/plain; charset=utf-8',
        'Cache-Control': result.kind === 'not-found' ? PUBLIC_CACHE_CONTROL : ERROR_CACHE_CONTROL,
      },
    });
  }
  const { meta } = result.book.manifest;
  const manifest = buildWebManifest({
    slug: result.book.slug,
    title: meta.title,
    description: meta.seo?.description || meta.description,
    cover: result.cover,
  });
  return new Response(JSON.stringify(manifest), {
    headers: {
      'Content-Type': 'application/manifest+json; charset=utf-8',
      'Cache-Control': PUBLIC_CACHE_CONTROL,
    },
  });
};
