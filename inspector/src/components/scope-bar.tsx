"use client";

import { useQuery } from "@tanstack/react-query";

import { get } from "@/lib/api";
import { useScope, useSetParams } from "@/lib/scope";
import type { ScopeView } from "@/lib/types";

function toParams(scope: ScopeView): Record<string, string | undefined> {
  const values: Record<string, string | undefined> = { user: undefined, agent: undefined, session: undefined };
  for (const segment of scope.path) {
    const [kind, ...rest] = segment.split("=");
    if (kind && kind in values) values[kind] = rest.join("=");
  }
  return values;
}

export function ScopeBar() {
  const scope = useScope();
  const setParams = useSetParams();
  const scopes = useQuery({ queryKey: ["scopes"], queryFn: () => get<ScopeView[]>("scopes") });
  const current = [scope.user && `user=${scope.user}`, scope.agent && `agent=${scope.agent}`, scope.session && `session=${scope.session}`]
    .filter(Boolean)
    .join(" / ");
  return (
    <label className="flex items-center gap-2 text-xs text-slate-600">
      Scope
      <select
        aria-label="Scope"
        className="max-w-72 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-900"
        value={current}
        onChange={(event) => {
          const picked = scopes.data?.find((item) => item.path.join(" / ") === event.target.value);
          setParams(picked ? toParams(picked) : { user: undefined, agent: undefined, session: undefined });
        }}
      >
        <option value="">whole project</option>
        {scopes.data
          ?.filter((item) => item.path.length > 0)
          .map((item) => (
            <option key={item.id} value={item.path.join(" / ")}>
              {item.path.join(" / ")}
            </option>
          ))}
      </select>
    </label>
  );
}
