export const SESSION_COOKIE = "am_session";

export type SessionConfig = {
  password: string;
  secret: string;
  sessionHours: number;
  maxFailures: number;
  lockoutMinutes: number;
};

export type ConfigResult = { ok: true; config: SessionConfig } | { ok: false; reason: string };

type Env = Record<string, string | undefined>;

const MIN_SECRET_LENGTH = 32;
const encoder = new TextEncoder();

function positiveNumber(env: Env, name: string, fallback: number): number | string {
  const raw = env[name];
  if (raw === undefined || raw.trim() === "") return fallback;
  const value = Number(raw);
  return Number.isFinite(value) && value > 0 ? value : `${name} must be a positive number`;
}

export function readConfig(env: Env): ConfigResult {
  const password = env.AGENTMEM_INSPECTOR_PASSWORD ?? "";
  const secret = env.AGENTMEM_INSPECTOR_SESSION_SECRET ?? "";
  if (!password) return { ok: false, reason: "Set AGENTMEM_INSPECTOR_PASSWORD to turn on inspector sign-in." };
  if (secret.length < MIN_SECRET_LENGTH) {
    return { ok: false, reason: `Set AGENTMEM_INSPECTOR_SESSION_SECRET to at least ${MIN_SECRET_LENGTH} characters.` };
  }
  const sessionHours = positiveNumber(env, "AGENTMEM_INSPECTOR_SESSION_HOURS", 12);
  const maxFailures = positiveNumber(env, "AGENTMEM_INSPECTOR_MAX_FAILURES", 5);
  const lockoutMinutes = positiveNumber(env, "AGENTMEM_INSPECTOR_LOCKOUT_MINUTES", 15);
  for (const value of [sessionHours, maxFailures, lockoutMinutes]) {
    if (typeof value === "string") return { ok: false, reason: value };
  }
  return {
    ok: true,
    config: {
      password,
      secret,
      sessionHours: sessionHours as number,
      maxFailures: Math.floor(maxFailures as number),
      lockoutMinutes: lockoutMinutes as number,
    },
  };
}

function toBase64Url(bytes: Uint8Array): string {
  return Buffer.from(bytes).toString("base64url");
}

function fromBase64Url(text: string): Uint8Array<ArrayBuffer> | null {
  const bytes = Buffer.from(text, "base64url");
  if (bytes.length === 0 || toBase64Url(bytes) !== text) return null;
  return new Uint8Array(bytes);
}

async function hmacKey(secret: string): Promise<CryptoKey> {
  return crypto.subtle.importKey("raw", encoder.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, [
    "sign",
    "verify",
  ]);
}

async function mac(secret: string, message: string): Promise<Uint8Array> {
  return new Uint8Array(await crypto.subtle.sign("HMAC", await hmacKey(secret), encoder.encode(message)));
}

export async function issueToken(config: SessionConfig, now: number): Promise<{ token: string; expires: number }> {
  const expires = now + config.sessionHours * 3_600_000;
  const payload = `v1.${expires}`;
  return { token: `${payload}.${toBase64Url(await mac(config.secret, payload))}`, expires };
}

export async function tokenIsValid(config: SessionConfig, token: string | undefined, now: number): Promise<boolean> {
  if (!token) return false;
  const parts = token.split(".");
  if (parts.length !== 3 || parts[0] !== "v1") return false;
  const [version, expiresText, signatureText] = parts as [string, string, string];
  const expires = Number(expiresText);
  if (!Number.isSafeInteger(expires) || expires <= now) return false;
  const signature = fromBase64Url(signatureText);
  if (signature === null) return false;
  return crypto.subtle.verify(
    "HMAC",
    await hmacKey(config.secret),
    signature,
    encoder.encode(`${version}.${expiresText}`),
  );
}

export async function passwordMatches(config: SessionConfig, given: string): Promise<boolean> {
  const expected = await mac(config.secret, `password.${config.password}`);
  return crypto.subtle.verify(
    "HMAC",
    await hmacKey(config.secret),
    new Uint8Array(expected),
    encoder.encode(`password.${given}`),
  );
}

export function sameOrigin(origin: string | null, host: string | null): boolean {
  if (origin === null) return true;
  if (host === null) return false;
  try {
    return new URL(origin).host === host;
  } catch {
    return false;
  }
}

type Attempts = { failures: number; firstAt: number; lockedUntil: number };

export class SignInLimiter {
  private readonly attempts = new Map<string, Attempts>();
  private readonly config: SessionConfig;

  constructor(config: SessionConfig) {
    this.config = config;
  }

  retryAfterSeconds(client: string, now: number): number {
    const entry = this.attempts.get(client);
    if (entry === undefined || entry.lockedUntil <= now) return 0;
    return Math.ceil((entry.lockedUntil - now) / 1000);
  }

  fail(client: string, now: number): void {
    const window = this.config.lockoutMinutes * 60_000;
    const current = this.attempts.get(client);
    const entry =
      current === undefined || now - current.firstAt > window ? { failures: 0, firstAt: now, lockedUntil: 0 } : current;
    entry.failures += 1;
    if (entry.failures >= this.config.maxFailures) entry.lockedUntil = now + window;
    this.attempts.set(client, entry);
    for (const [key, value] of this.attempts) {
      if (now - value.firstAt > window && value.lockedUntil <= now) this.attempts.delete(key);
    }
  }

  succeed(client: string): void {
    this.attempts.delete(client);
  }
}
