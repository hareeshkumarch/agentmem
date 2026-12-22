import type { ReactNode } from "react";

import { ApiError } from "@/lib/api";

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div role="status" className="px-4 py-6 text-sm text-slate-500">
      {label}…
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="px-4 py-6 text-sm text-slate-500">{children}</div>;
}

export function ErrorNote({ error }: { error: unknown }) {
  const message =
    error instanceof ApiError
      ? error.code === "not_found"
        ? `Nothing here for this scope. ${error.message}`
        : `${error.message} (${error.code})`
      : error instanceof Error
        ? error.message
        : "Something went wrong.";
  return (
    <div role="alert" data-testid="error-note" className="m-4 rounded border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-900">
      {message}
    </div>
  );
}

export function SectionTitle({ children, aside }: { children: ReactNode; aside?: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between border-b border-slate-200 px-4 py-2">
      <h2 className="text-xs font-semibold uppercase tracking-wide text-slate-500">{children}</h2>
      {aside ? <div className="text-xs text-slate-500">{aside}</div> : null}
    </div>
  );
}
