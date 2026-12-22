"use client";

import Link from "next/link";

import { StatusBadge } from "@/components/status-badge";
import { validRange } from "@/lib/format";
import { useScopeHref } from "@/lib/scope";
import type { Fact } from "@/lib/types";

export function FactRow({ fact, highlight }: { fact: Fact; highlight?: "added" | "removed" | "changed" }) {
  const href = useScopeHref();
  const marker =
    highlight === "added"
      ? "border-l-emerald-500"
      : highlight === "removed"
        ? "border-l-rose-500"
        : highlight === "changed"
          ? "border-l-amber-500"
          : "border-l-transparent";
  return (
    <li className={`flex items-start gap-3 border-b border-l-2 border-slate-100 px-4 py-2 ${marker}`}>
      <div className="min-w-0 flex-1">
        <Link href={href(`/facts/${fact.id}`)} className="text-sm text-slate-900 hover:underline">
          {fact.statement}
        </Link>
        <div className="mt-0.5 flex flex-wrap gap-x-3 text-xs text-slate-500">
          <span className="font-mono">{fact.predicate}</span>
          <span>{validRange(fact.valid_from, fact.valid_to)}</span>
          <span>confidence {fact.confidence.toFixed(2)}</span>
          <Link href={href(`/entities/${fact.subject.id}`)} className="hover:underline">
            timeline of {fact.subject.name}
          </Link>
          {fact.object.entity ? (
            <Link href={href(`/entities/${fact.object.entity.id}`)} className="hover:underline">
              timeline of {fact.object.entity.name}
            </Link>
          ) : null}
        </div>
      </div>
      <StatusBadge status={fact.display_status} />
    </li>
  );
}
