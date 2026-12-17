/**
 * Helpers for the publishing specs: the hosted reader's URL, service-role
 * reads of the LOCAL stack (books row, storage listings) and a tiny PNG
 * encoder for custom covers. Nothing here talks to anything but local hosts.
 */
import { deflateSync } from 'node:zlib';
import { requireLocalUrl, adminHeaders, type StackEnv } from './local-stack';

/** The hosted reader (`astro preview` of the hosted build), see playwright.config.ts. */
export function readerUrl(): string {
  return requireLocalUrl(process.env.READER_URL ?? 'http://127.0.0.1:4321', 'READER_URL');
}

export interface BookRowAdmin {
  id: string;
  owner_id: string;
  slug: string;
  title: string;
  is_published: boolean;
  current_publication: string | null;
  current_version: number | null;
  custom_cover_id: string | null;
  parsed_cover_prefix: string | null;
}

/** The books row read with the service role, or null when it is gone. */
export async function bookAdmin(env: StackEnv, bookId: string): Promise<BookRowAdmin | null> {
  const res = await fetch(
    `${env.url}/rest/v1/books?id=eq.${bookId}&select=id,owner_id,slug,title,is_published,current_publication,current_version,custom_cover_id,parsed_cover_prefix`,
    { headers: adminHeaders(env) },
  );
  if (!res.ok) throw new Error(`reading the book failed: HTTP ${res.status}`);
  const rows = (await res.json()) as BookRowAdmin[];
  return rows[0] ?? null;
}

/** Id of the newest book with this exact title (service role), or null. */
export async function findBookIdByTitle(env: StackEnv, title: string): Promise<string | null> {
  const res = await fetch(
    `${env.url}/rest/v1/books?title=eq.${encodeURIComponent(title)}&select=id&order=created_at.desc&limit=1`,
    { headers: adminHeaders(env) },
  );
  if (!res.ok) throw new Error(`finding the book failed: HTTP ${res.status}`);
  const rows = (await res.json()) as { id: string }[];
  return rows[0]?.id ?? null;
}

/** The current version's asset prefix and image srcs (service role). */
export async function currentImagesAdmin(
  env: StackEnv,
  bookId: string,
  version: number,
): Promise<{ assetPrefix: string; srcs: string[] }> {
  const res = await fetch(
    `${env.url}/rest/v1/manifest_versions?book_id=eq.${bookId}&version=eq.${version}&select=asset_prefix,manifest`,
    { headers: adminHeaders(env) },
  );
  if (!res.ok) throw new Error(`reading the version failed: HTTP ${res.status}`);
  const [row] = (await res.json()) as { asset_prefix: string; manifest: { blocks?: { src?: unknown }[] } }[];
  const srcs = (row?.manifest.blocks ?? [])
    .map((b) => b.src)
    .filter((s): s is string => typeof s === 'string');
  return { assetPrefix: row?.asset_prefix ?? '', srcs };
}

/** Every object name (files only, recursive) under `prefix` in `bucket`, listed with the service role. */
export async function listFilesAdmin(env: StackEnv, bucket: string, prefix: string): Promise<string[]> {
  const out: string[] = [];
  const res = await fetch(`${env.url}/storage/v1/object/list/${bucket}`, {
    method: 'POST',
    headers: adminHeaders(env),
    body: JSON.stringify({ prefix, limit: 1000, offset: 0 }),
  });
  if (!res.ok) throw new Error(`listing ${bucket}/${prefix} failed: HTTP ${res.status}`);
  for (const entry of (await res.json()) as { name: string; id: string | null }[]) {
    const path = `${prefix.replace(/\/+$/, '')}/${entry.name}`;
    if (entry.id === null) out.push(...(await listFilesAdmin(env, bucket, path)));
    else out.push(path);
  }
  return out;
}

// ------------------------------------------------------------------ PNG ---

const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    t[n] = c >>> 0;
  }
  return t;
})();

function crc32(buf: Buffer): number {
  let c = 0xffffffff;
  for (const byte of buf) c = CRC_TABLE[(c ^ byte) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function chunk(type: string, data: Buffer): Buffer {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length);
  const body = Buffer.concat([Buffer.from(type, 'ascii'), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body));
  return Buffer.concat([len, body, crc]);
}

/** A small opaque RGB PNG: two horizontal colour bands, so it is not a flat image. */
export function makePng(width: number, height: number, top: [number, number, number], bottom: [number, number, number]): Buffer {
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header[8] = 8; // bit depth
  header[9] = 2; // colour type: RGB
  const rows: Buffer[] = [];
  for (let y = 0; y < height; y++) {
    const [r, g, b] = y < height / 2 ? top : bottom;
    const row = Buffer.alloc(1 + width * 3);
    for (let x = 0; x < width; x++) row.set([r, g, b], 1 + x * 3);
    rows.push(row);
  }
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', header),
    chunk('IDAT', deflateSync(Buffer.concat(rows))),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}
