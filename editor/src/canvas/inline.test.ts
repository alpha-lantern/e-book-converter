import { renderInlineMarkdown } from '@codex/ui';
import {
  clipboardToParagraphs,
  domToRuns,
  getSelectionOffsets,
  markdownToRuns,
  neutralizeUnsafeLinks,
  renderInto,
  replaceText,
  runsText,
  runsToMarkdown,
  setLink,
  setSelectionOffsets,
  splitRuns,
  toggleMark,
  type Run,
} from './inline';

const t = (text: string, f: Partial<Run> = {}): Run => ({ text, bold: false, italic: false, href: null, ...f });

/** markdown -> DOM (as the editor shows it) -> markdown */
function roundTrip(md: string): string {
  const el = document.createElement('div');
  renderInto(el, md);
  return runsToMarkdown(domToRuns(el));
}

function domOf(html: string): HTMLElement {
  const el = document.createElement('div');
  el.innerHTML = html;
  return el;
}

describe('inline serializer: markdown <-> DOM', () => {
  it.each([
    '',
    'Plain text with no formatting.',
    'A quiet garden asks for **little attention** and gives back a place to *slow down*.',
    '***That is the whole method.***',
    'See [the guide](https://example.com/guide?a=1&b=2) for more.',
    'Write to [us](mailto:hello@example.com).',
    'A [**bold** link](https://example.com) here.',
    '**bold with *italic* inside**',
    '*italic with **bold** inside*',
    'Trailing **bold**',
    'Two [one](https://a.example) and [two](http://b.example/x) links.',
    'Line one\nline two',
  ])('keeps %j unchanged', (md) => {
    expect(roundTrip(md)).toBe(md);
  });

  it('keeps HTML-looking text as literal text (escaped on render, never parsed)', () => {
    const md = '<script>alert(1)</script> & <img src=x onerror=alert(1)> "quoted" \'single\'';
    const el = document.createElement('div');
    renderInto(el, md);
    expect(el.querySelector('script, img')).toBeNull();
    expect(el.textContent).toBe(md);
    expect(roundTrip(md)).toBe(md);
  });

  it('never turns unsafe link targets into links', () => {
    for (const md of [
      '[click](javascript:alert)',
      '[click](JAVASCRIPT:alert)',
      '[click](data:text/html;base64,PHNjcmlwdD4=)',
      '[click](vbscript:msgbox)',
      '[click](//evil.example)',
      '[click](https://ok.example/"onmouseover="x)',
    ]) {
      const el = document.createElement('div');
      renderInto(el, md);
      expect(el.querySelector('a')).toBeNull();
      // Stays literal text, exactly as typed.
      expect(roundTrip(md)).toBe(md);
    }
  });

  it('reads only bold, italic and safe links back from the DOM', () => {
    const el = domOf(
      '<b>b</b><strong>s</strong><i>i</i><em>e</em><u>u</u><span style="font-weight:700">x</span>' +
        '<a href="javascript:alert(1)">bad</a><a href="https://ok.example">ok</a><a href="https://a.example/(x)">paren</a>' +
        '<script>evil()</script><img src="x" onerror="evil()">',
    );
    // Inline styles are ignored in the editor (only paste reads them).
    expect(runsToMarkdown(domToRuns(el))).toBe(
      '**bs***ie*uxbad[ok](https://ok.example)[paren](https://a.example/%28x%29)',
    );
  });

  it('turns no-break spaces typed in contentEditable into spaces and drops the trailing <br>', () => {
    expect(runsToMarkdown(domToRuns(domOf('a b<br>')))).toBe('a b');
    expect(runsToMarkdown(domToRuns(domOf('a<br>b')))).toBe('a\nb');
  });

  it('serializes link labels with brackets as plain text (the syntax cannot hold them)', () => {
    expect(runsToMarkdown([t('see [1]', { href: 'https://x.example' })])).toBe('see [1]');
  });

  it('picks a spelling that renders back to the same formatting', () => {
    // Italic directly followed by bold is ambiguous in naive form ("*a***b**").
    const runs = [t('a', { italic: true }), t('b', { bold: true })];
    const md = runsToMarkdown(runs);
    expect(markdownToRuns(md)).toEqual(runs);
  });

  it('renders through @codex/ui exactly like the reader', () => {
    const md = 'x **y** [z](https://z.example)';
    const el = document.createElement('div');
    renderInto(el, md);
    expect(el.innerHTML).toBe(renderInlineMarkdown(md));
    expect(el.querySelector('a')?.getAttribute('rel')).toBe('nofollow noopener noreferrer');
  });
});

describe('run editing', () => {
  const runs = markdownToRuns('Hello **brave** world');

  it('splits at an offset, keeping formatting on both sides', () => {
    const [a, b] = splitRuns(runs, 9);
    expect(runsToMarkdown(a)).toBe('Hello **bra**');
    expect(runsToMarkdown(b)).toBe('**ve** world');
  });

  it('toggles bold on and off for a range', () => {
    const on = toggleMark(runs, 0, 5, 'bold');
    expect(runsToMarkdown(on)).toBe('**Hello** **brave** world');
    expect(runsToMarkdown(toggleMark(on, 0, 5, 'bold'))).toBe('Hello **brave** world');
    // Partly bold range: becomes fully bold.
    expect(runsToMarkdown(toggleMark(runs, 4, 9, 'bold'))).toBe('Hell**o brave** world');
  });

  it('adds and removes links', () => {
    const linked = setLink(runs, 12, 17, 'https://world.example');
    expect(runsToMarkdown(linked)).toBe('Hello **brave** [world](https://world.example)');
    expect(runsToMarkdown(setLink(linked, 12, 17, null))).toBe('Hello **brave** world');
  });

  it('replaces text keeping the format of the first replaced character', () => {
    expect(runsToMarkdown(replaceText(runs, 6, 11, 'bold'))).toBe('Hello **bold** world');
  });
});

describe('paste sanitizing', () => {
  it('keeps only bold, italic and safe links from HTML, splitting paragraphs', () => {
    const html =
      '<meta charset="utf-8"><style>p{color:red}</style><p>One <b>bold</b> <a href="https://ok.example" onclick="x()">link</a></p>' +
      '<p><img src=x onerror="alert(1)">Two <span style="font-style:italic">it</span> <a href="javascript:alert(1)">bad</a></p>' +
      '<script>alert(1)</script><iframe src="https://evil.example"></iframe>';
    const paras = clipboardToParagraphs(html, 'ignored');
    expect(paras.map(runsToMarkdown)).toEqual(['One **bold** [link](https://ok.example)', 'Two *it* bad']);
  });

  it('treats Google Docs’ <b style="font-weight:normal"> wrapper as not bold', () => {
    const html = '<b style="font-weight:normal" id="docs-internal-guid-1"><span>plain</span> <span style="font-weight:700">strong</span></b>';
    expect(clipboardToParagraphs(html, null).map(runsToMarkdown)).toEqual(['plain **strong**']);
  });

  it('keeps the markdown subset in plain text and neutralizes unsafe links', () => {
    const text = 'First **line**\ncontinues here.\n\nSecond [ok](https://ok.example) [bad](javascript:alert)\r\n\r\nThird <b>not html</b>';
    expect(clipboardToParagraphs(null, text).map(runsToMarkdown)).toEqual([
      'First **line** continues here.',
      'Second [ok](https://ok.example) bad',
      'Third <b>not html</b>',
    ]);
    expect(neutralizeUnsafeLinks('[a](https://x.example) [b](ftp://x)')).toBe('[a](https://x.example) b');
  });
});

describe('selection offsets', () => {
  it('maps DOM selections across formatting to text offsets and back', () => {
    const el = document.createElement('div');
    document.body.appendChild(el);
    renderInto(el, 'ab **cd** [ef](https://e.example) g');
    expect(runsText(domToRuns(el))).toBe('ab cd ef g');
    setSelectionOffsets(el, 4, 7);
    expect(getSelectionOffsets(el)).toEqual({ start: 4, end: 7 });
    expect(document.getSelection()?.toString()).toBe('d e');
    setSelectionOffsets(el, 10);
    expect(getSelectionOffsets(el)).toEqual({ start: 10, end: 10 });
    el.remove();
  });

  it('returns null when the selection is outside the element', () => {
    const a = document.createElement('div');
    const b = document.createElement('div');
    document.body.append(a, b);
    renderInto(a, 'aaa');
    renderInto(b, 'bbb');
    setSelectionOffsets(b, 1);
    expect(getSelectionOffsets(a)).toBeNull();
    a.remove();
    b.remove();
  });
});
