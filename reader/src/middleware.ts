// Headers for on-demand responses (hosted target: /b/<slug>, its manifest and
// sw.js). Prerendered pages get the same headers from `_headers` instead
// (astro.config.mjs). Astro itself adds the script/style CSP header.
import { defineMiddleware } from 'astro:middleware';
import { baseSecurityHeaders, readerEnv } from './server/bookRequest';

export const onRequest = defineMiddleware(async (context, next) => {
  const response = await next();
  if (context.isPrerendered) return response;

  for (const [name, value] of Object.entries(baseSecurityHeaders(readerEnv().noindex))) {
    if (!response.headers.has(name)) response.headers.set(name, value);
  }
  // frame-ancestors only works in a header; add it to Astro's CSP.
  const csp = response.headers.get('Content-Security-Policy');
  if (csp && !/frame-ancestors/.test(csp)) {
    response.headers.set('Content-Security-Policy', `${csp.trim().replace(/;?$/, ';')} frame-ancestors 'none'`);
  }
  return response;
});
