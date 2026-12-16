/** Reads a YouTube video id from a link or a bare id (CONTRACTS section 2). */
import { isValidYouTubeId } from '@codex/ui';

const HOSTS = new Set(['youtube.com', 'youtu.be', 'youtube-nocookie.com', 'music.youtube.com']);

export type YouTubeParse = { id: string } | { error: string };

export function parseYouTube(input: string): YouTubeParse {
  const raw = input.trim();
  if (!raw) return { error: 'Paste a YouTube link or video ID.' };
  if (isValidYouTubeId(raw)) return { id: raw };
  const withScheme = /^[a-z][a-z0-9+.-]*:/i.test(raw) ? raw : `https://${raw}`;
  let url: URL;
  try {
    url = new URL(withScheme);
  } catch {
    return { error: 'That does not look like a YouTube link.' };
  }
  const host = url.hostname.toLowerCase().replace(/^(www|m)\./, '');
  if ((url.protocol !== 'https:' && url.protocol !== 'http:') || !HOSTS.has(host)) {
    return { error: 'Only youtube.com and youtu.be links can be embedded.' };
  }
  let id: string | null = null;
  if (host === 'youtu.be') id = url.pathname.split('/')[1] ?? null;
  else id = url.searchParams.get('v') ?? /^\/(?:embed|shorts|live|v)\/([^/?#]+)/.exec(url.pathname)?.[1] ?? null;
  return id && isValidYouTubeId(id) ? { id } : { error: 'That link does not include a valid YouTube video ID.' };
}
