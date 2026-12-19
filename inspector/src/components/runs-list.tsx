"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useSearchParams } from "next/navigation";

import { Empty, ErrorNote, Loading, SectionTitle } from "@/components/states";
import { get } from "@/lib/api";
import { formatMoment } from "@/lib/format";
import { useScopeHref, useSetParams } from "@/lib/scope";
import type { RunSummary } from "@/lib/types";

export function RunsList() {
  const params = useSearchParams();
  const parent = params.get("parent") ?? "";
  const setParams = useSetParams();
  const href = useScopeHref();
  const runs = useQuery({
    queryKey: ["runs", parent],
    queryFn: () => get<RunSummary[]>("runs", { limit: 200, parent: parent || undefined }),
  });
  return (
    <div className="mx-auto max-w-6xl bg-white">
      <SectionTitle
        aside={
          parent ? (
            <button type="button" className="hover:underline" onClick={() => setParams({ parent: undefined })}>
              Showing children of {parent} · show all
            </button>
          ) : (
            "Most recent first"
          )
        }
      >
        Runs
      </SectionTitle>
      {runs.isPending ? <Loading label="Loading runs" /> : null}
      {runs.error ? <ErrorNote error={runs.error} /> : null}
      {runs.data && runs.data.length === 0 ? <Empty>No run has read or written memory yet.</Empty> : null}
      {runs.data && runs.data.length > 0 ? (
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-slate-500">
            <tr>
              <th className="px-4 py-2 font-medium">Run</th>
              <th className="px-4 py-2 font-medium">Started by</th>
              <th className="px-4 py-2 font-medium">Steps</th>
              <th className="px-4 py-2 font-medium">Reads</th>
              <th className="px-4 py-2 font-medium">Writes</th>
              <th className="px-4 py-2 font-medium">Last activity</th>
            </tr>
          </thead>
          <tbody>
            {runs.data.map((run) => (
              <tr key={run.run_id} className="border-t border-slate-100">
                <td className="px-4 py-2">
                  <Link href={href(`/runs/${encodeURIComponent(run.run_id)}`)} className="font-mono text-slate-900 hover:underline">
                    {run.run_id}
                  </Link>
                  {run.children ? (
                    <button
                      type="button"
                      className="ml-2 text-xs text-slate-500 hover:underline"
                      onClick={() => setParams({ parent: run.run_id })}
                    >
                      {run.children} sub-run{run.children === 1 ? "" : "s"}
                    </button>
                  ) : null}
                </td>
                <td className="px-4 py-2 font-mono text-xs text-slate-600">{run.parent_run_id ?? "—"}</td>
                <td className="px-4 py-2">{run.max_step ?? "—"}</td>
                <td className="px-4 py-2">{run.reads}</td>
                <td className="px-4 py-2">{run.operations}</td>
                <td className="px-4 py-2 text-xs text-slate-600">{formatMoment(run.last_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </div>
  );
}
