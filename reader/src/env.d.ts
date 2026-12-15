interface ImportMetaEnv {
  /** Supabase project URL used by the live preview (e.g. https://<project-ref>.supabase.co). */
  readonly PUBLIC_SUPABASE_URL?: string;
  /** Supabase anon/publishable key (browser-safe; access is governed by RLS). */
  readonly PUBLIC_SUPABASE_ANON_KEY?: string;
  /** Optional URL of a manifest to render at build time instead of the bundled fixture. */
  readonly PUBLIC_MANIFEST_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
