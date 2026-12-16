// @ts-check
import { defineConfig } from 'astro/config';
import react from '@astrojs/react';
import tailwindcss from '@tailwindcss/vite';
import AstroPwa from '@vite-pwa/astro';
import { writeFile } from 'node:fs/promises';
import { loadEnv } from 'vite';

// Until launch the reader must not be indexed (CONTRACTS section 6). Besides the
// <meta name="robots"> tag (Layout.astro) and robots.txt (src/pages/robots.txt.ts),
// the build writes a Cloudflare Pages `_headers` file with X-Robots-Tag.
// PUBLIC_NOINDEX=false (env or .env file) turns all three off.
const env = loadEnv(process.env.NODE_ENV === 'development' ? 'development' : 'production', process.cwd(), '');
const noindex = (process.env.PUBLIC_NOINDEX ?? env.PUBLIC_NOINDEX) !== 'false';

/** @type {import('astro').AstroIntegration} */
const noindexHeaders = {
  name: 'codex-noindex-headers',
  hooks: {
    'astro:build:done': async ({ dir }) => {
      if (!noindex) return;
      await writeFile(new URL('_headers', dir), '/*\n  X-Robots-Tag: noindex, nofollow\n');
    },
  },
};

// https://astro.build/config
export default defineConfig({
  integrations: [
    react(),
    noindexHeaders,
    AstroPwa({
      registerType: 'autoUpdate',
      injectRegister: false, // Manually injected in Layout.astro to maintain control
      manifest: {
        name: 'Project Codex Reader',
        short_name: 'Codex',
        description: 'A high-performance, SEO-optimized reader for Project Codex.',
        theme_color: '#ffffff',
        background_color: '#ffffff',
        display: 'standalone',
        icons: [
          {
            src: 'icons/icon-192.png',
            sizes: '192x192',
            type: 'image/png',
          },
          {
            src: 'icons/icon-512.png',
            sizes: '512x512',
            type: 'image/png',
          },
          {
            src: 'favicon.svg',
            sizes: 'any',
            type: 'image/svg+xml',
          },
        ],
      },
      workbox: {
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
    }),
  ],

  vite: {
    plugins: [tailwindcss()]
  }
});
