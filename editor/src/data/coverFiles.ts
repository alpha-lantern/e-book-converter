/**
 * Prepares a custom cover in the browser (docs/phase-3/CONTRACTS.md section 4):
 * the chosen image is decoded and redrawn on a canvas, which drops every bit
 * of metadata (EXIF, location, colour profiles), then written as
 *   - a WebP cover, longest side at most 1600 px, never upscaled;
 *   - two square PNG icons, 192 and 512 px, the cover centred on white.
 */
import { BackendError, type CoverFiles } from './backend';
import { COVER_FILE_MAX_BYTES } from './publishRules';

export const COVER_INPUT_TYPES = ['image/png', 'image/jpeg', 'image/webp'] as const;
export const COVER_INPUT_ACCEPT = COVER_INPUT_TYPES.join(',');
export const COVER_INPUT_MAX_BYTES = 10 * 1024 * 1024;
export const COVER_MAX_SIDE = 1600;
export const COVER_ICON_SIZES = [192, 512] as const;
/** Larger images are refused before drawing: decoding them can exhaust a phone's memory. */
export const COVER_MAX_PIXELS = 50_000_000;

export type CoverFileProblem = 'empty' | 'type' | 'too_large' | 'decode' | 'dimensions' | 'encode';

const MESSAGES: Record<CoverFileProblem, string> = {
  empty: 'This file is empty.',
  type: 'Choose a PNG, JPEG or WebP image.',
  too_large: 'This image is larger than 10 MB. Choose a smaller one.',
  decode: 'This image could not be read. It may be damaged; try another file.',
  dimensions: 'This image is too large to process (over 50 megapixels). Choose a smaller one.',
  encode:
    'This browser could not prepare the cover (it cannot create WebP images, or the result was over 5 MB). Try a recent version of Chrome, Edge or Firefox, or a smaller image.',
};

export function coverProblemMessage(problem: CoverFileProblem): string {
  return MESSAGES[problem];
}

/** Checks type and size before anything is decoded. */
export function findCoverFileProblem(file: Pick<File, 'type' | 'size'>): CoverFileProblem | null {
  if (!(COVER_INPUT_TYPES as readonly string[]).includes(file.type)) return 'type';
  if (file.size === 0) return 'empty';
  if (file.size > COVER_INPUT_MAX_BYTES) return 'too_large';
  return null;
}

export interface Size {
  width: number;
  height: number;
}

/** Scales (width, height) so the longest side is at most `max`; never upscales. */
export function fitWithin(width: number, height: number, max = COVER_MAX_SIDE): Size {
  if (!(width > 0 && height > 0)) throw new RangeError('image has no size');
  const scale = Math.min(1, max / Math.max(width, height));
  return { width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)) };
}

export interface Placement {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** Where to draw (width, height) on a `size` square: fitted whole and centred. */
export function squarePlacement(width: number, height: number, size: number): Placement {
  if (!(width > 0 && height > 0)) throw new RangeError('image has no size');
  // The longest side fills the square; small images are scaled up, unlike the cover itself.
  const scale = size / Math.max(width, height);
  const w = Math.min(size, Math.max(1, Math.round(width * scale)));
  const h = Math.min(size, Math.max(1, Math.round(height * scale)));
  return { x: Math.floor((size - w) / 2), y: Math.floor((size - h) / 2), width: w, height: h };
}

/** What prepareCoverFiles needs from the browser; tests pass fakes. */
export interface CoverCanvasDeps {
  decode(file: Blob): Promise<{ width: number; height: number; close?(): void } & CanvasImageSource>;
  createCanvas(width: number, height: number): {
    getContext(type: '2d'): Pick<CanvasRenderingContext2D, 'drawImage' | 'fillRect'> & {
      fillStyle: string | CanvasGradient | CanvasPattern;
      imageSmoothingEnabled?: boolean;
      imageSmoothingQuality?: ImageSmoothingQuality;
    } | null;
    toBlob(cb: (blob: Blob | null) => void, type?: string, quality?: number): void;
  };
}

const browserDeps: CoverCanvasDeps = {
  decode: (file) => createImageBitmap(file),
  createCanvas(width, height) {
    const c = document.createElement('canvas');
    c.width = width;
    c.height = height;
    return c;
  },
};

const fail = (problem: CoverFileProblem) => new BackendError('invalid_file', problem, coverProblemMessage(problem));

function encode(canvas: ReturnType<CoverCanvasDeps['createCanvas']>, type: string, quality?: number): Promise<Blob | null> {
  return new Promise((resolve) => {
    try {
      canvas.toBlob(resolve, type, quality);
    } catch {
      resolve(null);
    }
  });
}

function draw(deps: CoverCanvasDeps, image: CanvasImageSource, canvasSize: Size, at: Placement) {
  const canvas = deps.createCanvas(canvasSize.width, canvasSize.height);
  const ctx = canvas.getContext('2d');
  if (!ctx) throw fail('encode');
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = 'high';
  // White under everything: transparent areas become white, as on a page.
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, canvasSize.width, canvasSize.height);
  ctx.drawImage(image, at.x, at.y, at.width, at.height);
  return canvas;
}

/**
 * Validates, decodes and re-encodes `file` into the three cover files.
 * Throws BackendError('invalid_file', problem, readable message).
 */
export async function prepareCoverFiles(file: File, deps: CoverCanvasDeps = browserDeps): Promise<CoverFiles> {
  const problem = findCoverFileProblem(file);
  if (problem) throw fail(problem);

  let bitmap: Awaited<ReturnType<CoverCanvasDeps['decode']>>;
  try {
    bitmap = await deps.decode(file);
  } catch {
    throw fail('decode');
  }
  try {
    const { width, height } = bitmap;
    if (!(width > 0 && height > 0)) throw fail('decode');
    if (width * height > COVER_MAX_PIXELS) throw fail('dimensions');

    const coverSize = fitWithin(width, height, COVER_MAX_SIDE);
    const coverCanvas = draw(deps, bitmap, coverSize, { x: 0, y: 0, ...coverSize });
    let image = await encode(coverCanvas, 'image/webp', 0.85);
    if (image && image.type === 'image/webp' && image.size > COVER_FILE_MAX_BYTES) {
      image = await encode(coverCanvas, 'image/webp', 0.6);
    }
    // Browsers without a WebP encoder silently fall back to PNG; the server refuses that.
    if (!image || image.type !== 'image/webp' || image.size > COVER_FILE_MAX_BYTES) throw fail('encode');

    const icons: Blob[] = [];
    for (const size of COVER_ICON_SIZES) {
      const canvas = draw(deps, bitmap, { width: size, height: size }, squarePlacement(width, height, size));
      const png = await encode(canvas, 'image/png');
      if (!png || png.type !== 'image/png' || png.size > COVER_FILE_MAX_BYTES) throw fail('encode');
      icons.push(png);
    }
    return { image, icon192: icons[0], icon512: icons[1] };
  } finally {
    bitmap.close?.();
  }
}
