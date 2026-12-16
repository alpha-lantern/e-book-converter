import { listFolder, removeFolder, type StorageBucketLike } from './supabase';

/** In-memory bucket with the list/remove semantics of Supabase Storage. */
function fakeBucket(paths: string[], opts: { refuse?: (path: string) => boolean; failRemove?: boolean; pageSize?: number } = {}) {
  const objects = new Set(paths);
  const calls = { list: [] as Array<{ path: string; offset: number }>, remove: [] as string[][] };
  const bucket: StorageBucketLike = {
    async list(prefix, { limit, offset }) {
      calls.list.push({ path: prefix, offset });
      const names = new Map<string, boolean>(); // name -> isFolder
      for (const p of objects) {
        if (!p.startsWith(`${prefix}/`)) continue;
        const rest = p.slice(prefix.length + 1);
        const [head, ...tail] = rest.split('/');
        names.set(head, tail.length > 0 || names.get(head) === true);
      }
      const sorted = [...names.entries()].sort(([a], [b]) => a.localeCompare(b));
      const page = sorted.slice(offset, offset + Math.min(limit, opts.pageSize ?? limit));
      return { data: page.map(([name, folder]) => ({ name, id: folder ? null : `id-${name}` })), error: null };
    },
    async remove(list) {
      calls.remove.push(list);
      if (opts.failRemove) return { data: null, error: { message: 'Internal error: bucket backend down' } };
      // Like Storage under RLS: objects the caller may not delete are skipped silently.
      for (const p of list) if (!opts.refuse?.(p)) objects.delete(p);
      return { data: [], error: null };
    },
  };
  return { bucket, objects, calls };
}

const book = 'u1/b1';

describe('book file cleanup (Storage API)', () => {
  it('lists every object under the book folder, nested prefixes included', async () => {
    const { bucket } = fakeBucket([`${book}/p1/a.webp`, `${book}/p1/b.png`, `${book}/p2/c.webp`, `${book}/p2/sub/d.jpg`, 'u1/b2/p1/x.webp']);
    expect((await listFolder(bucket, book)).sort()).toEqual([
      `${book}/p1/a.webp`,
      `${book}/p1/b.png`,
      `${book}/p2/c.webp`,
      `${book}/p2/sub/d.jpg`,
    ]);
  });

  it('paginates long listings', async () => {
    const many = Array.from({ length: 2345 }, (_, i) => `${book}/p1/img-${String(i).padStart(5, '0')}.webp`);
    const { bucket, objects, calls } = fakeBucket(many);
    await removeFolder(bucket, book);
    expect(objects.size).toBe(0);
    expect(calls.list.filter((c) => c.path === `${book}/p1`).map((c) => c.offset).slice(0, 3)).toEqual([0, 1000, 2000]);
    expect(calls.remove.every((batch) => batch.length <= 1000)).toBe(true);
  });

  it('removes only the book’s own folder', async () => {
    const { bucket, objects } = fakeBucket([`${book}/p1/a.webp`, 'u1/b2/p1/a.webp', 'u2/b1/p1/a.webp']);
    await removeFolder(bucket, book);
    expect([...objects].sort()).toEqual(['u1/b2/p1/a.webp', 'u2/b1/p1/a.webp']);
  });

  it('does nothing for a book without images', async () => {
    const { bucket, calls } = fakeBucket([]);
    await removeFolder(bucket, book);
    expect(calls.remove).toEqual([]);
  });

  it('throws when remove fails', async () => {
    const { bucket, objects } = fakeBucket([`${book}/p1/a.webp`], { failRemove: true });
    await expect(removeFolder(bucket, book)).rejects.toBeTruthy();
    expect(objects.size).toBe(1);
  });

  it('throws when objects are silently left behind', async () => {
    const { bucket, objects } = fakeBucket([`${book}/p1/a.webp`, `${book}/p1/b.webp`], { refuse: (p) => p.endsWith('b.webp') });
    await expect(removeFolder(bucket, book)).rejects.toThrow(/left after remove/);
    // A retry once the cause is gone finishes the job.
    expect([...objects]).toEqual([`${book}/p1/b.webp`]);
  });

  it('throws when listing fails', async () => {
    const bucket: StorageBucketLike = {
      list: async () => ({ data: null, error: { message: 'boom' } }),
      remove: async () => ({ data: [], error: null }),
    };
    await expect(removeFolder(bucket, book)).rejects.toBeTruthy();
  });
});
