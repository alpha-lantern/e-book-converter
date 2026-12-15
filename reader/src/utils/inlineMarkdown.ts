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

/**
 * Converts the engine's inline emphasis markers (***bold italic***, **bold**,
 * *italic*) to HTML.
 *
 * Block content comes from arbitrary PDF text, so it is HTML-escaped FIRST and
 * only our own <strong>/<em> tags are introduced afterwards. The result is safe
 * to pass to dangerouslySetInnerHTML / set:html.
 */
export function renderInlineMarkdown(text: string | null | undefined): string {
  if (!text) return '';

  let html = escapeHtml(text);
  html = html.replace(/\*\*\*(.+?)\*\*\*/g, '<strong><em>$1</em></strong>');
  html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  html = html.replace(/\*(.+?)\*/g, '<em>$1</em>');
  return html;
}
