import { NextResponse, type NextRequest } from "next/server";

import { SESSION_COOKIE, readConfig, tokenIsValid } from "@/lib/session";

const PUBLIC_PATHS = ["/login", "/api/session", "/favicon.ico"];
const PUBLIC_PREFIXES = ["/_next/"];

function isPublic(pathname: string): boolean {
  return PUBLIC_PATHS.includes(pathname) || PUBLIC_PREFIXES.some((prefix) => pathname.startsWith(prefix));
}

export async function proxy(request: NextRequest) {
  const { pathname, search } = request.nextUrl;
  if (isPublic(pathname)) return NextResponse.next();
  const settings = readConfig(process.env);
  const isApi = pathname.startsWith("/api/");
  if (!settings.ok) {
    return isApi
      ? NextResponse.json({ error: { code: "inspector_not_configured", message: settings.reason } }, { status: 503 })
      : new NextResponse(settings.reason, { status: 503, headers: { "content-type": "text/plain; charset=utf-8" } });
  }
  if (await tokenIsValid(settings.config, request.cookies.get(SESSION_COOKIE)?.value, Date.now())) {
    return NextResponse.next();
  }
  if (isApi) {
    return NextResponse.json({ error: { code: "signed_out", message: "Sign in to the inspector first." } }, { status: 401 });
  }
  const login = new URL("/login", request.url);
  login.searchParams.set("next", `${pathname}${search}`);
  return NextResponse.redirect(login);
}
