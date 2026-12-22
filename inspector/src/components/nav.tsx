"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";

import { ScopeBar } from "@/components/scope-bar";
import { useScopeHref } from "@/lib/scope";

const LINKS = [
  { path: "/", label: "Memory" },
  { path: "/ask", label: "Ask" },
  { path: "/runs", label: "Runs" },
  { path: "/log", label: "Change log" },
  { path: "/review", label: "Duplicates" },
  { path: "/jobs", label: "Jobs" },
  { path: "/policy", label: "Policy" },
  { path: "/erase", label: "Erase" },
];

export function Nav() {
  const pathname = usePathname();
  const router = useRouter();
  const href = useScopeHref();
  if (pathname === "/login") return null;
  return (
    <header className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-white px-4 py-2">
      <div className="flex flex-wrap items-center gap-x-6 gap-y-1">
        <span className="text-sm font-semibold text-slate-900">agentmem inspector</span>
        <nav aria-label="Inspector" className="flex flex-wrap gap-1">
          {LINKS.map((link) => {
            const active = link.path === "/" ? pathname === "/" : pathname.startsWith(link.path);
            return (
              <Link
                key={link.path}
                href={href(link.path)}
                aria-current={active ? "page" : undefined}
                className={`rounded px-2 py-1 text-sm ${active ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-100"}`}
              >
                {link.label}
              </Link>
            );
          })}
        </nav>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <ScopeBar />
        <button
          type="button"
          className="rounded px-2 py-1 text-sm text-slate-600 hover:bg-slate-100"
          onClick={async () => {
            await fetch("/api/session", { method: "DELETE" });
            router.replace("/login");
            router.refresh();
          }}
        >
          Sign out
        </button>
      </div>
    </header>
  );
}
