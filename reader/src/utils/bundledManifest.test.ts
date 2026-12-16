import { describe, expect, it } from 'vitest';
import { assetBaseFromManifestUrl } from './bundledManifest';

describe('assetBaseFromManifestUrl', () => {
  it.each([
    ['https://cdn.example.com/books/x/manifest.json?v=1', 'https://cdn.example.com/books/x'],
    ['/data/book.json', '/data'],
    ['/book.json', ''],
    ['javascript:alert(1)', undefined],
    ['//evil.example/book.json', undefined],
  ])('%s -> %s', (url, expected) => {
    expect(assetBaseFromManifestUrl(url)).toBe(expected);
  });
});
