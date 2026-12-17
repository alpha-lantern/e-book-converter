// /b/<slug>/sw.js (hosted target only; injected by astro.config.mjs). Its path
// gives it the scope /b/<slug>/ without a Service-Worker-Allowed header.
import type { APIRoute } from 'astro';
import { ERROR_CACHE_CONTROL, PUBLIC_CACHE_CONTROL, lookupPublishedBook } from '../server/bookRequest';
import { publicationImageUrls } from '../server/publishedBook';
import { renderServiceWorker } from '../server/serviceWorker';
import { DEFAULT_ICONS, bookScope } from '../server/webManifest';

export const prerender = false;

export const GET: APIRoute = async ({ params }) => {
  const result = await lookupPublishedBook(params.slug);
  if (result.kind !== 'ok') {
    // A 404 makes the browser's update check fail; the installed worker then
    // sees the page's 404 and removes the offline copy itself.
    return new Response('', {
      status: result.kind === 'not-found' ? 404 : 503,
      headers: {
        'Content-Type': 'text/plain; charset=utf-8',
        'Cache-Control': result.kind === 'not-found' ? PUBLIC_CACHE_CONTROL : ERROR_CACHE_CONTROL,
      },
    });
  }
  const scope = bookScope(result.book.slug);
  const script = renderServiceWorker({
    publicationId: result.book.publicationId,
    scope,
    imageBaseUrl: result.assetBaseUrl,
    images: publicationImageUrls(result.book, result.assetBaseUrl),
    extra: [
      `${scope}manifest.webmanifest`,
      '/favicon.svg',
      '/favicon.ico',
      ...(result.cover ? [] : DEFAULT_ICONS.map((icon) => icon.src)),
    ],
  });
  return new Response(script, {
    headers: {
      'Content-Type': 'text/javascript; charset=utf-8',
      'Cache-Control': PUBLIC_CACHE_CONTROL,
    },
  });
};
