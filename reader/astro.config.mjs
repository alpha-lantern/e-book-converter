// @ts-check
import { defineConfig } from 'astro/config';
import react from '@astrojs/react';
import cloudflare from '@astrojs/cloudflare';
import tailwindcss from '@tailwindcss/vite';
import { AstroPWAIntegration as AstroPwa } from '@vite-pwa/astro';
import { readFile, writeFile } from 'node:fs/promises';
import { loadEnv } from 'vite';

const env = loadEnv(process.env.NODE_ENV === 'development' ? 'development' : 'production', process.cwd(), '');
/** @param {string} name */
const setting = (name) => process.env[name] ?? env[name];

// Two build targets (docs/phase-3/READER.md):
// - static (default): the single-book site rendered from PUBLIC_MANIFEST_URL or
//   the bundled manifest, with the reader-wide PWA. Base for self-hosting.
// - hosted (CODEX_READER_TARGET=cloudflare): the same prerendered pages plus
//   /b/<slug> rendered on request on Cloudflare, each book with its own
//   manifest and service worker. No reader-wide PWA, so the two never conflict.
const hosted = setting('CODEX_READER_TARGET') === 'cloudflare';

// Until launch the reader must not be indexed (phase-2 CONTRACTS section 6).
// Besides <meta name="robots"> (Layout.astro), robots.txt and the middleware
// (on-demand pages), the build writes X-Robots-Tag into `_headers`.
// PUBLIC_NOINDEX=false turns all of them off.
const noindex = setting('PUBLIC_NOINDEX') !== 'false';

/** @param {string | undefined} value */
function httpOrigin(value) {
  if (!value) return null;
  try {
    const url = new URL(value);
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.origin : null;
  } catch {
    return null;
  }
}

// CSP (phase-3 CONTRACTS section 7). Astro emits script-src/style-src with the
// hashes of its own inline scripts: a <meta> tag on prerendered pages, a
// response header on on-demand ones. Images: self, Supabase storage, the
// manifest's own origin (static build) and YouTube thumbnails.
const imgOrigins = [
  ...new Set(
    [httpOrigin(setting('PUBLIC_SUPABASE_URL')), httpOrigin(setting('PUBLIC_MANIFEST_URL'))].filter(Boolean),
  ),
];
/** @type {NonNullable<Exclude<NonNullable<import('astro').AstroUserConfig['security']>['csp'], boolean | undefined>['directives']>} */
const cspDirectives = [
  "default-src 'self'",
  `img-src 'self' ${[...imgOrigins, 'https://i.ytimg.com'].join(' ')}`,
  'frame-src https://www.youtube-nocookie.com',
  "connect-src 'self'",
  "font-src 'self'",
  "manifest-src 'self'",
  "worker-src 'self'",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'none'",
];

// Headers for files served from the static output (Cloudflare `_headers`).
// Only directives a <meta> CSP cannot carry; both policies apply together.
const staticHeaders = [
  '/*',
  ...(noindex ? ['  X-Robots-Tag: noindex, nofollow'] : []),
  '  X-Content-Type-Options: nosniff',
  '  Referrer-Policy: strict-origin-when-cross-origin',
  '  X-Frame-Options: DENY',
  "  Content-Security-Policy: frame-ancestors 'none'; object-src 'none'; base-uri 'self'",
  '',
].join('\n');

/** @type {import('astro').AstroIntegration} */
const codexHeaders = {
  name: 'codex-headers',
  hooks: {
    'astro:build:done': async ({ dir }) => {
      // The Cloudflare adapter may write `_headers` too (immutable /_astro/*): append, don't replace.
      const file = new URL('_headers', dir);
      const existing = await readFile(file, 'utf8').catch(() => '');
      await writeFile(file, existing ? `${staticHeaders}\n${existing}` : staticHeaders);
    },
  },
};

/** @type {import('astro').AstroIntegration} */
const hostedRoutes = {
  name: 'codex-hosted-routes',
  hooks: {
    'astro:config:setup': ({ injectRoute }) => {
      injectRoute({ pattern: '/b/[slug]', entrypoint: './src/hosted/BookPage.astro', prerender: false });
      injectRoute({
        pattern: '/b/[slug]/manifest.webmanifest',
        entrypoint: './src/hosted/webmanifest.ts',
        prerender: false,
      });
      injectRoute({ pattern: '/b/[slug]/sw.js', entrypoint: './src/hosted/sw.ts', prerender: false });
    },
  },
};

const staticPwa = AstroPwa({
  registerType: 'autoUpdate',
  injectRegister: false, // Registered in Layout.astro (static build only)
  // globPatterns below already precaches the icons; including them again duplicates entries.
  includeManifestIcons: false,
  manifest: {
    name: 'Project Codex Reader',
    short_name: 'Codex',
    description: 'A high-performance, SEO-optimized reader for Project Codex.',
    theme_color: '#ffffff',
    background_color: '#ffffff',
    display: 'standalone',
    icons: [
      { src: 'icons/icon-192.png', sizes: '192x192', type: 'image/png' },
      { src: 'icons/icon-512.png', sizes: '512x512', type: 'image/png' },
      { src: 'favicon.svg', sizes: 'any', type: 'image/svg+xml' },
    ],
  },
  generateSW: {
    globPatterns: ['**/*.{html,js,css,svg,png,ico}'],
    runtimeCaching: [
      {
        urlPattern: ({ url }) => url.pathname.endsWith('.json'),
        handler: 'NetworkFirst',
        options: {
          cacheName: 'codex-data-cache',
          expiration: {
            maxEntries: 10,
            maxAgeSeconds: 60 * 60 * 24 * 7, // 1 week
          },
          cacheableResponse: {
            statuses: [0, 200],
          },
        },
      },
    ],
  },
});

// https://astro.build/config
export default defineConfig({
  output: 'static',
  ...(hosted
    ? {
        // Prerendering stays in Node so the static pages build exactly as in the static target.
        // passthrough: the reader does not transform images, so no Cloudflare Images binding.
        adapter: cloudflare({ prerenderEnvironment: 'node', imageService: 'passthrough' }),
        // The reader keeps no sessions; this stops the adapter from requiring a KV namespace.
        session: { driver: { entrypoint: 'unstorage/drivers/memory' } },
      }
    : {}),
  integrations: [react(), codexHeaders, ...(hosted ? [hostedRoutes] : [staticPwa])],

  // No markdown here; avoids Shiki's inline styles under CSP.
  markdown: { syntaxHighlight: false },

  security: {
    // Layout.astro adds style-src-attr at render time (not accepted in this list).
    csp: { directives: cspDirectives },
  },

  vite: {
    plugins: [tailwindcss()],
    define: {
      __CODEX_STATIC_PWA__: JSON.stringify(!hosted),
      __CODEX_HOSTED__: JSON.stringify(hosted),
    },
  },
});
