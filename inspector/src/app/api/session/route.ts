import { NextRequest, NextResponse } from "next/server";

import {
  SESSION_COOKIE,
  SignInLimiter,
  issueToken,
  passwordMatches,
  readConfig,
  sameOrigin,
  type SessionConfig,
} from "@/lib/session";

let limiter: SignInLimiter | null = null;
let limiterSettings = "";

function limiterFor(config: SessionConfig): SignInLimiter {
  const settings = `${config.maxFailures}:${config.lockoutMinutes}`;
  if (limiter === null || settings !== limiterSettings) {
    limiter = new SignInLimiter(config);
    limiterSettings = settings;
  }
  return limiter;
}

function clientOf(request: NextRequest): string {
  if (process.env.AGENTMEM_INSPECTOR_TRUST_FORWARDED_FOR !== "true") return "all clients";
  const first = request.headers.get("x-forwarded-for")?.split(",")[0]?.trim();
  return first || "unknown";
}

function refuse(status: number, code: string, message: string, headers?: Record<string, string>) {
  return NextResponse.json({ error: { code, message } }, { status, headers });
}

export async function POST(request: NextRequest) {
  const settings = readConfig(process.env);
  if (!settings.ok) return refuse(503, "inspector_not_configured", settings.reason);
  if (!sameOrigin(request.headers.get("origin"), request.headers.get("host"))) {
    return refuse(403, "cross_origin", "Sign-in requests must come from the inspector itself.");
  }
  const config = settings.config;
  const limits = limiterFor(config);
  const client = clientOf(request);
  const now = Date.now();
  const wait = limits.retryAfterSeconds(client, now);
  if (wait > 0) {
    return refuse(429, "too_many_attempts", "Too many wrong passwords. Try again later.", { "Retry-After": String(wait) });
  }
  let password = "";
  try {
    const body: unknown = await request.json();
    if (typeof body === "object" && body !== null && "password" in body && typeof body.password === "string") {
      password = body.password;
    }
  } catch {
    return refuse(400, "bad_request", "Send the password as JSON.");
  }
  if (!(await passwordMatches(config, password))) {
    limits.fail(client, now);
    return refuse(401, "wrong_password", "That password is not right.");
  }
  limits.succeed(client);
  const { token, expires } = await issueToken(config, now);
  const response = NextResponse.json({ signed_in: true, expires_at: new Date(expires).toISOString() });
  response.cookies.set(SESSION_COOKIE, token, {
    httpOnly: true,
    sameSite: "strict",
    secure: request.nextUrl.protocol === "https:",
    path: "/",
    expires: new Date(expires),
  });
  return response;
}

export async function DELETE(request: NextRequest) {
  if (!sameOrigin(request.headers.get("origin"), request.headers.get("host"))) {
    return refuse(403, "cross_origin", "Sign-out requests must come from the inspector itself.");
  }
  const response = NextResponse.json({ signed_in: false });
  response.cookies.set(SESSION_COOKIE, "", { httpOnly: true, sameSite: "strict", path: "/", maxAge: 0 });
  return response;
}
