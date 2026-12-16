const HTML_ESCAPES: Record<string, string> = {
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;',
};

/** Escapes text so it can be inserted into HTML as literal characters. */
export function escapeHtml(text: string): string {
  return text.replace(/[&<>"']/g, (ch) => HTML_ESCAPES[ch]);
}

export const MAX_LINK_URL_LENGTH = 2000;

// Scheme check on the raw string: case-insensitive, no leading junk. Encoded
// schemes ("%6Aavascript:", "&#106;avascript:") simply fail this prefix test.
const LINK_SCHEME_RE = /^(?:https?:\/\/|mailto:)/i;
// Whitespace, control characters and the characters CONTRACTS section 2 forbids.
const LINK_FORBIDDEN_RE = /[\s\u0000-\u001f\u007f<>"]/;

/**
 * True when `url` may be used as a link target (CONTRACTS section 2):
 * `https:`, `http:` or `mailto:`, at most 2 000 chars, no whitespace or `<>"`.
 */
export function isSafeLinkUrl(url: unknown): url is string {
  return (
    typeof url === 'string' &&
    url.length > 0 &&
    url.length <= MAX_LINK_URL_LENGTH &&
    LINK_SCHEME_RE.test(url) &&
    !LINK_FORBIDDEN_RE.test(url)
  );
}

// `[text](url)`: the text has no brackets (nested brackets are not links), the
// URL no parentheses or whitespace. Anything that does not match, or whose URL
// is not safe, stays literal text.
const LINK_RE = /\[([^[\]]+)\]\(([^()\s]+)\)/g;
// Private-use characters mark where rendered links go back in. They are removed
// from the input first, so content cannot forge a marker.
const MARK_OPEN = '\uE000';
const MARK_CLOSE = '\uE001';
const MARKER_CHARS_RE = /[\uE000\uE001]/g;
const MARKER_RE = /\uE000(\d+)\uE001/g;

function renderEmphasis(text: string): string {
  let html = escapeHtml(text);
  html = html.replace(/\*\*\*(.+?)\*\*\*/g, '<strong><em>$1</em></strong>');
  html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  html = html.replace(/\*(.+?)\*/g, '<em>$1</em>');
  return html;
}

/**
 * Converts the inline markup of block content to HTML: emphasis
 * (***bold italic***, **bold**, *italic*) and links `[text](url)`.
 *
 * Block content is untrusted (PDF text, editor input), so all text is
 * HTML-escaped FIRST and only our own <strong>/<em>/<a> tags are introduced
 * afterwards; link URLs must pass `isSafeLinkUrl` and are attribute-escaped.
 * Invalid links render as plain text. The result is safe to pass to
 * dangerouslySetInnerHTML / set:html.
 */
export function renderInlineMarkdown(text: string | null | undefined): string {
  if (!text) return '';

  const links: string[] = [];
  const marked = text.replace(MARKER_CHARS_RE, '').replace(LINK_RE, (whole, label: string, url: string) => {
    if (!label.trim() || !isSafeLinkUrl(url)) return whole;
    links.push(
      `<a href="${escapeHtml(url)}" rel="nofollow noopener noreferrer" target="_blank">${renderEmphasis(label)}</a>`,
    );
    return `${MARK_OPEN}${links.length - 1}${MARK_CLOSE}`;
  });

  const html = renderEmphasis(marked);
  return links.length ? html.replace(MARKER_RE, (_m, i: string) => links[Number(i)]) : html;
}
