import type { Scope } from "@/lib/types";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
  }
}

type Query = Record<string, string | number | boolean | null | undefined>;

function buildUrl(path: string, query: Query): string {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(query)) {
    if (value !== undefined && value !== null && value !== "") params.set(name, String(value));
  }
  const suffix = params.toString();
  return `/api/am/v1/${path}${suffix ? `?${suffix}` : ""}`;
}

function parse(text: string): unknown {
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}

async function decode<T>(response: Response): Promise<T> {
  const text = await response.text();
  const payload = parse(text);
  if (payload === undefined) {
    throw new ApiError(response.status, "unreadable_response", `The server answered ${response.status} with something that is not JSON.`);
  }
  if (!response.ok) {
    const error = (payload as { error?: { code?: string; message?: string } } | null)?.error;
    const code = error?.code ?? "http_error";
    const message = error?.message ?? response.statusText;
    throw new ApiError(response.status, code, message);
  }
  return payload as T;
}

export function scopeQuery(scope: Scope): Query {
  return { user: scope.user, agent: scope.agent, session: scope.session };
}

export function scopeBody(scope: Scope): Scope {
  const body: Scope = {};
  if (scope.user) body.user = scope.user;
  if (scope.agent) body.agent = scope.agent;
  if (scope.session) body.session = scope.session;
  return body;
}

export async function get<T>(path: string, query: Query = {}): Promise<T> {
  return decode<T>(await fetch(buildUrl(path, query), { cache: "no-store" }));
}

async function send<T>(method: "POST" | "PUT" | "PATCH" | "DELETE", path: string, body: unknown, query: Query): Promise<T> {
  return decode<T>(
    await fetch(buildUrl(path, query), {
      method,
      headers: { "content-type": "application/json", "idempotency-key": `inspector-${crypto.randomUUID()}` },
      body: JSON.stringify(body ?? {}),
    }),
  );
}

export function post<T>(path: string, body: unknown, query: Query = {}): Promise<T> {
  return send<T>("POST", path, body, query);
}

export function put<T>(path: string, body: unknown): Promise<T> {
  return send<T>("PUT", path, body, {});
}

export function patch<T>(path: string, body: unknown): Promise<T> {
  return send<T>("PATCH", path, body, {});
}

export function remove<T>(path: string, query: Query = {}): Promise<T> {
  return send<T>("DELETE", path, null, query);
}
