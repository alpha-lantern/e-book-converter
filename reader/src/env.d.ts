interface ImportMetaEnv {
  /** Supabase project URL (e.g. https://<project-ref>.supabase.co). Hosted target: get_published_book and public images. */
  readonly PUBLIC_SUPABASE_URL?: string;
  /** Supabase anon/publishable key (browser-safe; access is governed by RLS and the RPC's grants). */
  readonly PUBLIC_SUPABASE_ANON_KEY?: string;
  /** Optional URL of a manifest to render at build time instead of the bundled fixture. */
  readonly PUBLIC_MANIFEST_URL?: string;
  /** Search-engine indexing: anything but "false" (the default) emits noindex meta, robots.txt and X-Robots-Tag. */
  readonly PUBLIC_NOINDEX?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}

/** True in the static build (reader-wide PWA), false in the hosted target. Set in astro.config.mjs. */
declare const __CODEX_STATIC_PWA__: boolean;
/** True in the hosted (Cloudflare) build: `/` is a minimal landing page, not the bundled book. */
declare const __CODEX_HOSTED__: boolean;
