import { NextRequest, NextResponse } from "next/server";

import { SESSION_COOKIE, readConfig, sameOrigin, tokenIsValid } from "@/lib/session";

const FORWARDED_HEADERS = ["content-type", "x-agentmem-run", "x-agentmem-step", "x-agentmem-parent-run", "idempotency-key"];

async function forward(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  const base = process.env.AGENTMEM_URL;
  const key = process.env.AGENTMEM_API_KEY;
  if (!base || !key) {
    return NextResponse.json(
      { error: { code: "inspector_not_configured", message: "Set AGENTMEM_URL and AGENTMEM_API_KEY for the inspector." } },
      { status: 500 },
    );
  }
  const settings = readConfig(process.env);
  if (!settings.ok) {
    return NextResponse.json({ error: { code: "inspector_not_configured", message: settings.reason } }, { status: 503 });
  }
  if (!(await tokenIsValid(settings.config, request.cookies.get(SESSION_COOKIE)?.value, Date.now()))) {
    return NextResponse.json({ error: { code: "signed_out", message: "Sign in to the inspector first." } }, { status: 401 });
  }
  if (request.method !== "GET" && !sameOrigin(request.headers.get("origin"), request.headers.get("host"))) {
    return NextResponse.json(
      { error: { code: "cross_origin", message: "Changes must come from the inspector itself." } },
      { status: 403 },
    );
  }
  const { path } = await context.params;
  if (path[0] !== "v1") {
    return NextResponse.json({ error: { code: "not_found", message: "Only /v1 routes are proxied." } }, { status: 404 });
  }
  const target = new URL(path.map(encodeURIComponent).join("/"), base.endsWith("/") ? base : `${base}/`);
  request.nextUrl.searchParams.forEach((value, name) => target.searchParams.append(name, value));
  const headers = new Headers({ Authorization: `Bearer ${key}`, "X-Agentmem-Actor": "inspector" });
  for (const name of FORWARDED_HEADERS) {
    const value = request.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  const hasBody = request.method !== "GET" && request.method !== "HEAD";
  try {
    const upstream = await fetch(target, {
      method: request.method,
      headers,
      body: hasBody ? await request.text() : undefined,
      cache: "no-store",
    });
    return new NextResponse(await upstream.text(), {
      status: upstream.status,
      headers: { "content-type": upstream.headers.get("content-type") ?? "application/json" },
    });
  } catch (error) {
    const message = error instanceof Error ? error.message : "unknown error";
    return NextResponse.json({ error: { code: "upstream_unreachable", message } }, { status: 502 });
  }
}

export const GET = forward;
export const POST = forward;
export const PATCH = forward;
export const PUT = forward;
export const DELETE = forward;
export const dynamic = "force-dynamic";
