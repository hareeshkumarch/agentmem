"use client";

import Link from "next/link";

import { formatMoment } from "@/lib/format";
import { useScopeHref } from "@/lib/scope";
import type { Operation } from "@/lib/types";

export function OperationRow({ operation }: { operation: Operation }) {
  const href = useScopeHref();
  const explanation = typeof operation.payload.explanation === "string" ? operation.payload.explanation : null;
  const result = typeof operation.payload.result_fact_id === "string" ? operation.payload.result_fact_id : null;
  return (
    <li className="border-b border-slate-100 px-4 py-2 text-sm">
      <div className="flex flex-wrap items-baseline gap-x-3">
        <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-xs text-slate-800">{operation.kind}</span>
        <span className="text-slate-900">{operation.rule}</span>
      </div>
      {explanation ? <p className="mt-0.5 text-xs text-slate-600">{explanation}</p> : null}
      <div className="mt-0.5 flex flex-wrap gap-x-3 text-xs text-slate-500">
        <span>#{operation.seq}</span>
        <span>{formatMoment(operation.at)}</span>
        <span>by {operation.actor}</span>
        {operation.run_id ? (
          <Link href={href(`/runs/${encodeURIComponent(operation.run_id)}`, { step: operation.step === null ? undefined : String(operation.step) })} className="hover:underline">
            {operation.run_id}
            {operation.step !== null ? ` step ${operation.step}` : ""}
          </Link>
        ) : null}
        {result ? (
          <Link href={href(`/facts/${result}`)} className="hover:underline">
            resulting fact
          </Link>
        ) : null}
      </div>
    </li>
  );
}
