import { describe, expect, it } from 'vitest';
import { escapeHtml, isSafeLinkUrl, renderInlineMarkdown } from './inlineMarkdown';

describe('renderInlineMarkdown', () => {
  it('escapes HTML in block content', () => {
    expect(renderInlineMarkdown('<img src=x onerror=alert(1)>')).toBe('&lt;img src=x onerror=alert(1)&gt;');
    expect(renderInlineMarkdown('<script>alert("x")</script>')).toBe(
      '&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;',
    );
  });

  it('still renders emphasis markers', () => {
    expect(renderInlineMarkdown('a ***b*** **c** *d*')).toBe(
      'a <strong><em>b</em></strong> <strong>c</strong> <em>d</em>',
    );
  });

  it('escapes HTML inside emphasis', () => {
    expect(renderInlineMarkdown('**<b onclick="x">hi</b>**')).toBe(
      '<strong>&lt;b onclick=&quot;x&quot;&gt;hi&lt;/b&gt;</strong>',
    );
  });

  it('handles empty input', () => {
    expect(renderInlineMarkdown(undefined)).toBe('');
    expect(renderInlineMarkdown(null)).toBe('');
  });
});

describe('escapeHtml', () => {
  it('escapes all five special characters', () => {
    expect(escapeHtml(`&<>"'`)).toBe('&amp;&lt;&gt;&quot;&#39;');
  });
});

const A = (href: string, text: string) =>
  `<a href="${href}" rel="nofollow noopener noreferrer" target="_blank">${text}</a>`;

describe('links', () => {
  it('renders https, http and mailto links', () => {
    expect(renderInlineMarkdown('see [docs](https://example.com/a?b=1&c=2) now')).toBe(
      `see ${A('https://example.com/a?b=1&amp;c=2', 'docs')} now`,
    );
    expect(renderInlineMarkdown('[x](http://example.com)')).toBe(A('http://example.com', 'x'));
    expect(renderInlineMarkdown('[mail](mailto:a@example.com)')).toBe(A('mailto:a@example.com', 'mail'));
    expect(renderInlineMarkdown('[X](HTTPS://EXAMPLE.COM)')).toBe(A('HTTPS://EXAMPLE.COM', 'X'));
  });

  it('escapes the link text and renders emphasis inside and around it', () => {
    expect(renderInlineMarkdown('[**<b>hi</b>**](https://e.com)')).toBe(
      A('https://e.com', '<strong>&lt;b&gt;hi&lt;/b&gt;</strong>'),
    );
    expect(renderInlineMarkdown('**a [b](https://e.com) c**')).toBe(
      `<strong>a ${A('https://e.com', 'b')} c</strong>`,
    );
  });

  it('renders several links', () => {
    expect(renderInlineMarkdown('[a](https://a.com) and [b](https://b.com)')).toBe(
      `${A('https://a.com', 'a')} and ${A('https://b.com', 'b')}`,
    );
  });

  it.each([
    ['javascript:', '[x](javascript:alert(1))'],
    ['javascript: no parens', '[x](javascript:alert`1`)'],
    ['mixed-case javascript', '[x](JaVaScRiPt:alert)'],
    ['data:', '[x](data:text/html;base64,PHNjcmlwdD4=)'],
    ['vbscript:', '[x](vbscript:msgbox)'],
    ['percent-encoded scheme', '[x](%6Aavascript:alert)'],
    ['entity-encoded scheme', '[x](&#106;avascript:alert)'],
    ['leading space', '[x]( https://e.com)'],
    ['tab in scheme', '[x](java\tscript:alert)'],
    ['protocol-relative', '[x](//evil.com)'],
    ['relative path', '[x](/path)'],
    ['quote breaking out of href', '[x](https://e.com/"onmouseover="alert(1))'],
    ['angle brackets', '[x](https://e.com/<script>)'],
    ['empty text', '[](https://e.com)'],
    ['whitespace-only text', '[ ](https://e.com)'],
  ])('renders %s as plain escaped text', (_name, input) => {
    const html = renderInlineMarkdown(input);
    expect(html).not.toContain('<a ');
    expect(html).toBe(escapeHtml(input));
  });

  it('never lets a quote or tag out of an attribute', () => {
    const html = renderInlineMarkdown('[x](https://e.com/"><img src=x onerror=alert(1)>)');
    expect(html).not.toContain('<a ');
    expect(html).not.toContain('<img');
    expect(html).not.toMatch(/"\s*onerror/);
  });

  it('escapes single quotes in a valid URL', () => {
    expect(renderInlineMarkdown("[x](https://e.com/it's)")).toBe(A('https://e.com/it&#39;s', 'x'));
  });

  it('does not treat nested brackets as a link', () => {
    const html = renderInlineMarkdown('[a [b] c](https://e.com)');
    expect(html).toBe('[a [b] c](https://e.com)');
  });

  it('treats URLs with parentheses or over 2000 chars as plain text', () => {
    expect(renderInlineMarkdown('[w](https://en.wikipedia.org/wiki/A_(b))')).not.toContain('<a ');
    const long = `https://e.com/${'a'.repeat(2000)}`;
    expect(renderInlineMarkdown(`[x](${long})`)).not.toContain('<a ');
    const max = `https://e.com/${'a'.repeat(2000 - 'https://e.com/'.length)}`;
    expect(renderInlineMarkdown(`[x](${max})`)).toContain('<a ');
  });

  it('ignores forged placeholder characters in content', () => {
    const html = renderInlineMarkdown('\uE0000\uE001 [x](https://e.com)');
    expect(html).toBe(`0 ${A('https://e.com', 'x')}`);
  });

  it('isSafeLinkUrl', () => {
    expect(isSafeLinkUrl('https://e.com')).toBe(true);
    expect(isSafeLinkUrl('mailto:a@b.c')).toBe(true);
    expect(isSafeLinkUrl('ftp://e.com')).toBe(false);
    expect(isSafeLinkUrl('https://e.com/a b')).toBe(false);
    expect(isSafeLinkUrl(undefined)).toBe(false);
  });
});
