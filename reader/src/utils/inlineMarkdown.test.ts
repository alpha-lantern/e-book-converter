import { describe, expect, it } from 'vitest';
import { escapeHtml, renderInlineMarkdown } from './inlineMarkdown';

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
