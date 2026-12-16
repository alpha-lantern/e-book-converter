import type { APIRoute } from 'astro';

// Disallow everything until launch (CONTRACTS section 6); PUBLIC_NOINDEX=false opens it up.
const noindex = import.meta.env.PUBLIC_NOINDEX !== 'false';

export const GET: APIRoute = () =>
  new Response(noindex ? 'User-agent: *\nDisallow: /\n' : 'User-agent: *\nAllow: /\n', {
    headers: { 'Content-Type': 'text/plain; charset=utf-8' },
  });
