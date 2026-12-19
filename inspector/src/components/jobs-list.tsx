"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "next/navigation";

import { Empty, ErrorNote, Loading, SectionTitle } from "@/components/states";
import { Button, Field, inputClass } from "@/components/ui";
import { get, post } from "@/lib/api";
import { formatMoment } from "@/lib/format";
import { useSetParams } from "@/lib/scope";
import type { Job, JobStatus } from "@/lib/types";

const STATUSES: JobStatus[] = ["queued", "running", "succeeded", "failed", "dead", "cancelled"];
const FINISHED = new Set<JobStatus>(["failed", "dead", "cancelled"]);

export function JobsList() {
  const params = useSearchParams();
  const setParams = useSetParams();
  const client = useQueryClient();
  const status = params.get("status") ?? "";
  const jobs = useQuery({
    queryKey: ["jobs", status],
    queryFn: () => get<Job[]>("jobs", { status: status || undefined, limit: 200 }),
    refetchInterval: 3000,
  });
  const act = useMutation({
    mutationFn: ({ id, action }: { id: string; action: "cancel" | "retry" }) => post<Job>(`jobs/${id}/${action}`, {}),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["jobs"] }),
  });
  return (
    <div className="mx-auto max-w-6xl bg-white">
      <div className="flex items-end gap-4 border-b border-slate-200 px-4 py-3">
        <Field label="Status">
          <select aria-label="Status" value={status} onChange={(event) => setParams({ status: event.target.value || undefined })} className={inputClass}>
            <option value="">any</option>
            {STATUSES.map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>
        </Field>
      </div>
      <SectionTitle aside="Refreshes every 3 seconds">Background jobs</SectionTitle>
      {jobs.isPending ? <Loading label="Loading jobs" /> : null}
      {jobs.error ? <ErrorNote error={jobs.error} /> : null}
      {act.error ? <ErrorNote error={act.error} /> : null}
      {jobs.data && jobs.data.length === 0 ? <Empty>No jobs.</Empty> : null}
      <ul>
        {jobs.data?.map((job) => (
          <li key={job.id} className="flex items-start justify-between gap-4 border-b border-slate-100 px-4 py-2 text-sm">
            <div>
              <p className="text-slate-900">
                <span className="mr-2 rounded bg-slate-100 px-1.5 py-0.5 font-mono text-xs">{job.status}</span>
                {job.kind} · attempt {job.attempts} of {job.max_attempts}
                {job.result ? ` · ${job.result.facts.length} fact(s) written` : ""}
              </p>
              <p className="mt-0.5 text-xs text-slate-500">
                created {formatMoment(job.created_at)}
                {job.finished_at ? ` · finished ${formatMoment(job.finished_at)}` : ""}
                {job.run_id ? ` · ${job.run_id}` : ""}
              </p>
              {job.error ? <p className="mt-0.5 text-xs text-rose-800">{job.error}</p> : null}
            </div>
            <div className="flex gap-2">
              {job.status === "queued" || job.status === "running" ? (
                <Button disabled={act.isPending || job.cancel_requested} onClick={() => act.mutate({ id: job.id, action: "cancel" })}>
                  {job.cancel_requested ? "Cancelling" : "Cancel"}
                </Button>
              ) : null}
              {FINISHED.has(job.status) ? (
                <Button disabled={act.isPending} onClick={() => act.mutate({ id: job.id, action: "retry" })}>
                  Retry
                </Button>
              ) : null}
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}
