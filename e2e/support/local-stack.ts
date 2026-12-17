/**
 * Access to the LOCAL Supabase stack for test setup: env, the localhost guard,
 * the auth admin API (seeding users), REST as a signed-in user, and the local
 * mail catcher (Mailpit/Inbucket) for confirmation emails.
 *
 * Everything here refuses to run against anything but a local host, because the
 * service-role key can do anything. Values come from `supabase status -o env`
 * (loaded by `./dev e2e`); nothing is hardcoded and keys are never logged.
 */

const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]', '::1', 'host.docker.internal']);

export function requireLocalUrl(value: string | undefined, name: string): string {
  if (!value) {
    throw new Error(`${name} is not set. Start the local stack and run the suite with ./dev e2e.`);
  }
  const url = new URL(value);
  if (!['http:', 'https:'].includes(url.protocol) || !LOCAL_HOSTS.has(url.hostname)) {
    throw new Error(`Refusing to run: ${name} must point at a LOCAL Supabase stack, not ${url.host}.`);
  }
  return value.replace(/\/+$/, '');
}

export interface StackEnv {
  url: string;
  anonKey: string;
  serviceRoleKey: string;
  mailUrl: string;
}

export function stackEnv(): StackEnv {
  const url = requireLocalUrl(process.env.SUPABASE_URL ?? process.env.API_URL, 'SUPABASE_URL');
  const anonKey = process.env.SUPABASE_ANON_KEY ?? process.env.ANON_KEY;
  const serviceRoleKey = process.env.SUPABASE_SERVICE_ROLE_KEY ?? process.env.SERVICE_ROLE_KEY;
  if (!anonKey || !serviceRoleKey) {
    throw new Error('Anon/service-role keys are not set. Run the suite with ./dev e2e.');
  }
  // `supabase status -o env` prints INBUCKET_URL (older CLIs) or MAILPIT_URL.
  const mailUrl = requireLocalUrl(
    process.env.MAILPIT_URL ?? process.env.INBUCKET_URL ?? 'http://127.0.0.1:54324',
    'MAILPIT_URL',
  );
  return { url, anonKey, serviceRoleKey, mailUrl };
}

export interface TestUser {
  id: string;
  email: string;
  password: string;
}

/** Service-role headers for test setup and checks. LOCAL stack only (stackEnv() enforces it). */
export function adminHeaders(env: StackEnv): Record<string, string> {
  return {
    apikey: env.serviceRoleKey,
    Authorization: `Bearer ${env.serviceRoleKey}`,
    'Content-Type': 'application/json',
  };
}

export function uniqueEmail(label: string): string {
  const run = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
  return `e2e-${label}-${run}@example.test`;
}

export function strongPassword(): string {
  return `E2e-${crypto.randomUUID()}!`;
}

/** Creates a confirmed user through the local admin API. */
export async function createUser(env: StackEnv, label: string): Promise<TestUser> {
  const email = uniqueEmail(label);
  const password = strongPassword();
  const res = await fetch(`${env.url}/auth/v1/admin/users`, {
    method: 'POST',
    headers: adminHeaders(env),
    body: JSON.stringify({ email, password, email_confirm: true }),
  });
  if (!res.ok) throw new Error(`creating test user failed: HTTP ${res.status}`);
  const body = (await res.json()) as { id: string };
  return { id: body.id, email, password };
}

/** Deletes a user; their profile and books cascade. Storage objects stay (local only). */
export async function deleteUser(env: StackEnv, userId: string): Promise<void> {
  const res = await fetch(`${env.url}/auth/v1/admin/users/${encodeURIComponent(userId)}`, {
    method: 'DELETE',
    headers: adminHeaders(env),
  });
  if (!res.ok && res.status !== 404) throw new Error(`deleting test user failed: HTTP ${res.status}`);
}

export async function deleteUserByEmail(env: StackEnv, email: string): Promise<void> {
  const res = await fetch(`${env.url}/auth/v1/admin/users?per_page=1000`, { headers: adminHeaders(env) });
  if (!res.ok) return;
  const body = (await res.json()) as { users?: { id: string; email?: string }[] };
  const user = body.users?.find((u) => u.email === email);
  if (user) await deleteUser(env, user.id);
}

/** Password sign-in through GoTrue; returns the user's access token. */
export async function signInApi(env: StackEnv, user: TestUser): Promise<string> {
  const res = await fetch(`${env.url}/auth/v1/token?grant_type=password`, {
    method: 'POST',
    headers: { apikey: env.anonKey, 'Content-Type': 'application/json' },
    body: JSON.stringify({ email: user.email, password: user.password }),
  });
  if (!res.ok) throw new Error(`sign-in failed: HTTP ${res.status}`);
  return ((await res.json()) as { access_token: string }).access_token;
}

export function userHeaders(env: StackEnv, token: string): Record<string, string> {
  return { apikey: env.anonKey, Authorization: `Bearer ${token}` };
}

/**
 * Waits for the newest email to `to` in the local mail catcher and returns the
 * first link in it whose URL contains `/auth/v1/verify` (the confirmation link).
 * Uses the Mailpit API (supabase CLI >= 2.x); older stacks ran Inbucket.
 */
export async function waitForConfirmationLink(
  env: StackEnv,
  to: string,
  timeoutMs = 30_000,
): Promise<string> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const search = await fetch(
      `${env.mailUrl}/api/v1/search?query=${encodeURIComponent(`to:"${to}"`)}&limit=1`,
    );
    if (search.ok) {
      const { messages } = (await search.json()) as { messages?: { ID: string }[] };
      if (messages?.length) {
        const msg = await fetch(`${env.mailUrl}/api/v1/message/${encodeURIComponent(messages[0].ID)}`);
        const { HTML = '', Text = '' } = (await msg.json()) as { HTML?: string; Text?: string };
        const match = `${HTML}\n${Text}`.match(/https?:\/\/[^\s"'<>]+\/auth\/v1\/verify[^\s"'<>]*/);
        if (match) return match[0].replaceAll('&amp;', '&');
      }
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error('no confirmation email arrived in the local mail catcher');
}
