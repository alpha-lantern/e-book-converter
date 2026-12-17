import { describe, expect, it } from 'vitest';
import { classicCore, renderServiceWorker } from './serviceWorker';

const config = {
  publicationId: '22222222-2222-4222-8222-222222222222',
  scope: '/b/calm/',
  imageBaseUrl: 'https://proj.supabase.co/storage/v1/object/public/published/b1/p1/',
  images: ['https://proj.supabase.co/storage/v1/object/public/published/b1/p1/assets/a.webp'],
  extra: ['/b/calm/manifest.webmanifest'],
};

describe('renderServiceWorker', () => {
  it('is a classic script with the config and helpers inlined', () => {
    const script = renderServiceWorker(config);
    expect(script).not.toMatch(/^\s*(export|import)\s/m);
    expect(script).toContain('function cacheNameFor(');
    expect(script).toContain('"publicationId":"22222222-2222-4222-8222-222222222222"');
    // Parses as a (non-module) script.
    expect(() => new Function(script)).not.toThrow();
  });

  it('changes when the publication changes, so browsers install the new worker', () => {
    const next = renderServiceWorker({ ...config, publicationId: '33333333-3333-4333-8333-333333333333' });
    expect(next).not.toBe(renderServiceWorker(config));
  });

  it('cannot break out of the config literal', () => {
    const script = renderServiceWorker({ ...config, images: ['https://x/</script> '] });
    expect(script).not.toContain('</script>');
    expect(script).not.toContain(' ');
  });

  it('strips only line-leading exports', () => {
    expect(classicCore('export const A = 1;\nexport function f() {}\nconst s = "export x";')).toBe(
      'const A = 1;\nfunction f() {}\nconst s = "export x";',
    );
  });
});
