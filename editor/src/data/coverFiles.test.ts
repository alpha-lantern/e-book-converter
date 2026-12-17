import { BackendError } from './backend';
import {
  COVER_INPUT_MAX_BYTES,
  coverProblemMessage,
  findCoverFileProblem,
  fitWithin,
  prepareCoverFiles,
  squarePlacement,
  type CoverCanvasDeps,
} from './coverFiles';
import { COVER_FILE_MAX_BYTES, coverFilesProblem, isPublicationBehind, slugProblem, timestampMicros } from './publishRules';

function imageFile(type = 'image/png', size?: number, name = 'cover.png'): File {
  const f = new File(['fake image bytes'], name, { type });
  if (size !== undefined) Object.defineProperty(f, 'size', { value: size });
  return f;
}

/** Records every canvas and draw; toBlob answers with a blob of the asked type (or `encodeAs`). */
function fakeDeps(width: number, height: number, opts: { encodeAs?: (type: string) => string | null; blobSize?: number; decodeFails?: boolean } = {}) {
  const canvases: Array<{ width: number; height: number; draws: number[][]; fills: number[][]; fillStyle: string; encoded: string[] }> = [];
  let closed = false;
  const deps: CoverCanvasDeps = {
    async decode() {
      if (opts.decodeFails) throw new DOMException('bad image', 'InvalidStateError');
      return Object.assign({ width, height, close: () => void (closed = true) }) as unknown as Awaited<ReturnType<CoverCanvasDeps['decode']>>;
    },
    createCanvas(w, h) {
      const rec = { width: w, height: h, draws: [] as number[][], fills: [] as number[][], fillStyle: '', encoded: [] as string[] };
      canvases.push(rec);
      const ctx = {
        get fillStyle() {
          return rec.fillStyle;
        },
        set fillStyle(v: string) {
          rec.fillStyle = v;
        },
        imageSmoothingEnabled: false,
        imageSmoothingQuality: 'low' as ImageSmoothingQuality,
        fillRect: (...a: number[]) => void rec.fills.push(a),
        drawImage: (_img: unknown, ...a: number[]) => void rec.draws.push(a),
      };
      return {
        getContext: () => ctx as never,
        toBlob(cb, type = 'image/png') {
          rec.encoded.push(type);
          const out = opts.encodeAs ? opts.encodeAs(type) : type;
          if (out === null) return cb(null);
          const blob = new Blob(['x'], { type: out });
          if (opts.blobSize !== undefined) Object.defineProperty(blob, 'size', { value: opts.blobSize });
          cb(blob);
        },
      };
    },
  };
  return { deps, canvases, wasClosed: () => closed };
}

async function problemOf(p: Promise<unknown>): Promise<string> {
  try {
    await p;
  } catch (err) {
    expect(err).toBeInstanceOf(BackendError);
    expect((err as BackendError).code).toBe('invalid_file');
    return (err as BackendError).message;
  }
  throw new Error('expected a failure');
}

describe('cover file validation', () => {
  it('accepts PNG, JPEG and WebP up to 10 MB', () => {
    expect(findCoverFileProblem(imageFile('image/png'))).toBeNull();
    expect(findCoverFileProblem(imageFile('image/jpeg'))).toBeNull();
    expect(findCoverFileProblem(imageFile('image/webp', COVER_INPUT_MAX_BYTES))).toBeNull();
  });

  it('refuses other types, empty files and files over 10 MB', () => {
    expect(findCoverFileProblem(imageFile('image/gif'))).toBe('type');
    expect(findCoverFileProblem(imageFile('image/svg+xml'))).toBe('type');
    expect(findCoverFileProblem(imageFile(''))).toBe('type');
    expect(findCoverFileProblem(imageFile('image/png', 0))).toBe('empty');
    expect(findCoverFileProblem(imageFile('image/png', COVER_INPUT_MAX_BYTES + 1))).toBe('too_large');
    expect(coverProblemMessage('too_large')).toMatch(/10 MB/);
  });
});

describe('cover size maths', () => {
  it('fits the longest side within 1600 px, keeping the aspect ratio', () => {
    expect(fitWithin(3200, 4800)).toEqual({ width: 1067, height: 1600 });
    expect(fitWithin(4000, 1000)).toEqual({ width: 1600, height: 400 });
    expect(fitWithin(1600, 1600)).toEqual({ width: 1600, height: 1600 });
  });

  it('never upscales a small cover', () => {
    expect(fitWithin(600, 900)).toEqual({ width: 600, height: 900 });
  });

  it('never rounds a side to zero', () => {
    expect(fitWithin(10_000, 2)).toEqual({ width: 1600, height: 1 });
  });

  it('rejects images without a size', () => {
    expect(() => fitWithin(0, 100)).toThrow(RangeError);
  });

  it('centres the image on a square, longest side filling it', () => {
    expect(squarePlacement(1000, 1500, 512)).toEqual({ x: 85, y: 0, width: 341, height: 512 });
    expect(squarePlacement(1500, 1000, 192)).toEqual({ x: 0, y: 32, width: 192, height: 128 });
    expect(squarePlacement(800, 800, 192)).toEqual({ x: 0, y: 0, width: 192, height: 192 });
    // Small images are scaled up for icons.
    expect(squarePlacement(100, 50, 512)).toEqual({ x: 0, y: 128, width: 512, height: 256 });
  });
});

describe('prepareCoverFiles', () => {
  it('writes a WebP cover within 1600 px and two square PNG icons on white', async () => {
    const { deps, canvases, wasClosed } = fakeDeps(2400, 3600);
    const files = await prepareCoverFiles(imageFile('image/jpeg', undefined, 'scan.jpg'), deps);
    expect(files.image.type).toBe('image/webp');
    expect(files.icon192.type).toBe('image/png');
    expect(files.icon512.type).toBe('image/png');

    const [cover, i192, i512] = canvases;
    expect([cover.width, cover.height]).toEqual([1067, 1600]);
    expect(cover.draws).toEqual([[0, 0, 1067, 1600]]);
    expect(cover.encoded).toEqual(['image/webp']);
    expect([i192.width, i192.height, i512.width, i512.height]).toEqual([192, 192, 512, 512]);
    expect(i512.draws).toEqual([[85, 0, 341, 512]]);
    for (const c of canvases) {
      expect(c.fillStyle).toBe('#ffffff');
      expect(c.fills).toEqual([[0, 0, c.width, c.height]]);
    }
    expect(wasClosed()).toBe(true);
  });

  it('refuses the wrong type before decoding', async () => {
    const decode = vi.fn();
    expect(await problemOf(prepareCoverFiles(imageFile('image/gif'), { ...fakeDeps(1, 1).deps, decode }))).toBe('type');
    expect(decode).not.toHaveBeenCalled();
  });

  it('reports images that cannot be decoded', async () => {
    expect(await problemOf(prepareCoverFiles(imageFile(), fakeDeps(1, 1, { decodeFails: true }).deps))).toBe('decode');
  });

  it('refuses images over 50 megapixels', async () => {
    const { deps, canvases, wasClosed } = fakeDeps(10_000, 6_000);
    expect(await problemOf(prepareCoverFiles(imageFile(), deps))).toBe('dimensions');
    expect(canvases).toEqual([]);
    expect(wasClosed()).toBe(true);
  });

  it('fails clearly when the browser cannot encode WebP (falls back to PNG)', async () => {
    const { deps } = fakeDeps(800, 1200, { encodeAs: () => 'image/png' });
    const err = prepareCoverFiles(imageFile(), deps);
    expect(await problemOf(err)).toBe('encode');
  });

  it('retries at lower quality when the WebP is over 5 MB, then gives up', async () => {
    const { deps, canvases } = fakeDeps(1600, 1600, { blobSize: COVER_FILE_MAX_BYTES + 1 });
    expect(await problemOf(prepareCoverFiles(imageFile(), deps))).toBe('encode');
    expect(canvases[0].encoded).toEqual(['image/webp', 'image/webp']);
  });
});

describe('publishing rules', () => {
  it('validates slugs like the server', () => {
    expect(slugProblem('home-composting-guide')).toBeNull();
    expect(slugProblem('a1')).toBeNull();
    expect(slugProblem('')).toMatch(/Enter/);
    for (const bad of ['Home', 'two--hyphens', '-start', 'end-', 'has space', 'ü', 'a'.repeat(201)]) {
      expect(slugProblem(bad)).toMatch(/lowercase/);
    }
  });

  it('checks the prepared cover files', () => {
    const ok = { image: new Blob(['x'], { type: 'image/webp' }), icon192: new Blob(['x'], { type: 'image/png' }), icon512: new Blob(['x'], { type: 'image/png' }) };
    expect(coverFilesProblem(ok)).toBeNull();
    expect(coverFilesProblem({ ...ok, image: new Blob(['x'], { type: 'image/png' }) })).toMatch(/type/);
    expect(coverFilesProblem({ ...ok, icon512: new Blob([], { type: 'image/png' }) })).toMatch(/missing/);
  });

  it('compares Postgres timestamps to the microsecond', () => {
    const a = '2026-12-17T10:00:00.123456+00:00';
    expect(timestampMicros(a)).toBe(Date.parse('2026-12-17T10:00:00Z') * 1000 + 123456);
    expect(timestampMicros('2026-12-17T10:00:00.5+00:00') - timestampMicros('2026-12-17T10:00:00+00:00')).toBe(500000);
    expect(timestampMicros('2026-12-17T10:00:00Z')).toBe(Date.parse('2026-12-17T10:00:00Z') * 1000);
  });

  it('is behind for a newer version or a later book change, not for the publish itself', () => {
    const pub = { version: 3, publishedAt: '2026-12-17T10:00:00.123456+00:00' };
    expect(isPublicationBehind(pub, { currentVersion: 3, updatedAt: pub.publishedAt })).toBe(false);
    expect(isPublicationBehind(pub, { currentVersion: 4, updatedAt: pub.publishedAt })).toBe(true);
    // Same millisecond, later microsecond: Date.parse alone would miss it.
    expect(isPublicationBehind(pub, { currentVersion: 3, updatedAt: '2026-12-17T10:00:00.123457+00:00' })).toBe(true);
    expect(isPublicationBehind(pub, { currentVersion: 3, updatedAt: '2026-12-17T09:59:59+00:00' })).toBe(false);
  });
});
