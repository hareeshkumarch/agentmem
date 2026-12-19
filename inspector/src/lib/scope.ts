"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useMemo } from "react";

import type { Scope } from "@/lib/types";

const KEYS = ["user", "agent", "session"] as const;

export function useScope(): Scope {
  const params = useSearchParams();
  const user = params.get("user") ?? undefined;
  const agent = params.get("agent") ?? undefined;
  const session = params.get("session") ?? undefined;
  return useMemo(() => ({ user, agent, session }), [user, agent, session]);
}

export function useScopeHref(): (path: string, extra?: Record<string, string | undefined>) => string {
  const params = useSearchParams();
  return useCallback(
    (path: string, extra: Record<string, string | undefined> = {}) => {
      const next = new URLSearchParams();
      for (const key of KEYS) {
        const value = params.get(key);
        if (value) next.set(key, value);
      }
      for (const [name, value] of Object.entries(extra)) {
        if (value) next.set(name, value);
      }
      const query = next.toString();
      return query ? `${path}?${query}` : path;
    },
    [params],
  );
}

export function useSetParams(): (changes: Record<string, string | undefined>) => void {
  const params = useSearchParams();
  const router = useRouter();
  return useCallback(
    (changes: Record<string, string | undefined>) => {
      const next = new URLSearchParams(params.toString());
      for (const [name, value] of Object.entries(changes)) {
        if (value) next.set(name, value);
        else next.delete(name);
      }
      const query = next.toString();
      router.replace(query ? `?${query}` : "?", { scroll: false });
    },
    [params, router],
  );
}
