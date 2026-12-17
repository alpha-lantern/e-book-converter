/// <reference types="vitest/config" />
// Vitest runs through Astro's Vite config so `.astro` components compile in tests
// (src/hosted/BookPage.test.ts renders /b/<slug>/ with the Container API).
import { getViteConfig } from 'astro/config';

export default getViteConfig({
  test: {
    include: ['src/**/*.test.{ts,tsx}'],
  },
});
