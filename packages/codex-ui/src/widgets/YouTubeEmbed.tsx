import { useState } from 'react';
import type { CodexBlock, CodexStyle } from '../types';
import { snakeToCamel } from '../style/styleUtils';

/** YouTube video ids are exactly 11 chars of [A-Za-z0-9_-]. */
const VIDEO_ID_RE = /^[A-Za-z0-9_-]{11}$/;
const MAX_TITLE_LENGTH = 200;
const DEFAULT_TITLE = 'YouTube Video';

export function isValidYouTubeId(value: unknown): value is string {
  return typeof value === 'string' && VIDEO_ID_RE.test(value);
}

export interface YouTubeWidget {
  videoId: string;
  title?: string;
}

/**
 * Reads a `widget` block as a YouTube embed (CONTRACTS section 2):
 * `properties: {kind: "youtube", video_id: <11 chars>, title?: <= 200 chars}`.
 * Returns null for anything else, which the renderers then skip.
 */
export function youTubeWidgetOf(block: Pick<CodexBlock, 'type' | 'properties'>): YouTubeWidget | null {
  if (block.type !== 'widget') return null;
  const props = block.properties;
  if (!props || typeof props !== 'object' || props.kind !== 'youtube') return null;
  if (!isValidYouTubeId(props.video_id)) return null;
  const title = props.title;
  if (title !== undefined && (typeof title !== 'string' || title.length > MAX_TITLE_LENGTH)) return null;
  return title ? { videoId: props.video_id, title } : { videoId: props.video_id };
}

interface YouTubeEmbedProps {
  videoId: string;
  title?: string;
  style?: CodexStyle | null;
}

function PlayIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      aria-hidden="true"
      className="w-8 h-8 md:w-10 md:h-10 text-white fill-current ml-1"
    >
      <polygon points="6 3 20 12 6 21 6 3" />
    </svg>
  );
}

/**
 * Player URL for a video id. Uses the privacy-enhanced youtube-nocookie host:
 * the reader's CSP allows only this frame origin (phase-3 CONTRACTS section 7).
 */
export function youTubeEmbedUrl(videoId: string): string {
  return `https://www.youtube-nocookie.com/embed/${encodeURIComponent(videoId)}?autoplay=1&rel=0`;
}

/**
 * Click-to-load YouTube player: shows the thumbnail and only creates the
 * iframe (and so loads the player) after the reader clicks or presses Enter/Space.
 */
export function YouTubeEmbed({ videoId, title = DEFAULT_TITLE, style }: YouTubeEmbedProps) {
  const [isLoaded, setIsLoaded] = useState(false);
  // Defence in depth: the id is interpolated into URLs.
  if (!isValidYouTubeId(videoId)) return null;
  const camelStyle = snakeToCamel(style ?? undefined);

  const thumbnailUrl = `https://i.ytimg.com/vi/${videoId}/hqdefault.jpg`;
  const embedUrl = youTubeEmbedUrl(videoId);

  if (isLoaded) {
    return (
      <div className="relative w-full aspect-video rounded-xl overflow-hidden shadow-lg my-8" style={camelStyle}>
        <iframe
          src={embedUrl}
          title={title}
          allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share"
          allowFullScreen
          className="absolute inset-0 w-full h-full border-0"
        />
      </div>
    );
  }

  return (
    <div
      className="relative w-full aspect-video rounded-xl overflow-hidden shadow-lg my-8 group cursor-pointer bg-gray-100"
      style={camelStyle}
      onClick={() => setIsLoaded(true)}
      role="button"
      aria-label={`Play video: ${title}`}
      tabIndex={0}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          setIsLoaded(true);
        }
      }}
    >
      <img
        src={thumbnailUrl}
        alt={title}
        onError={(e) => {
          const img = e.currentTarget;
          const fallback = `https://i.ytimg.com/vi/${videoId}/mqdefault.jpg`;
          if (img.src !== fallback) img.src = fallback;
        }}
        className="absolute inset-0 w-full h-full object-cover transition-transform duration-300 group-hover:scale-105"
        loading="lazy"
      />
      <div className="absolute inset-0 flex items-center justify-center bg-black/10 group-hover:bg-black/20 transition-colors duration-300">
        <div className="w-16 h-16 md:w-20 md:h-20 bg-red-600 rounded-full flex items-center justify-center shadow-2xl transition-transform duration-300 group-hover:scale-110">
          <PlayIcon />
        </div>
      </div>
      <div className="absolute bottom-0 left-0 right-0 p-4 bg-gradient-to-t from-black/60 to-transparent">
        <span className="text-white font-medium truncate block">{title}</span>
      </div>
    </div>
  );
}

export default YouTubeEmbed;
