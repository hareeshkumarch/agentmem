"use client";

import { useQuery } from "@tanstack/react-query";
import { useParams, useSearchParams } from "next/navigation";

import { FactRow } from "@/components/fact-row";
import { OperationRow } from "@/components/operation-row";
import { Empty, ErrorNote, Loading, SectionTitle } from "@/components/states";
import { get } from "@/lib/api";
import { formatMoment } from "@/lib/format";
import { useSetParams } from "@/lib/scope";
import type { RunSummary, StepView } from "@/lib/types";

const LAST_STEP = 2_147_483_647;

export function RunViewer() {
  const { runId } = useParams<{ runId: string }>();
  const run = decodeURIComponent(runId);
  const params = useSearchParams();
  const setParams = useSetParams();
  const summary = useQuery({
    queryKey: ["runs", "all"],
    queryFn: () => get<RunSummary[]>("runs", { limit: 500 }),
  });
  const listed = summary.data?.find((item) => item.run_id === run)?.max_step ?? null;
  const requested = params.get("step");
  const probe = useQuery({
    queryKey: ["step", run, LAST_STEP],
    queryFn: () => get<StepView>(`runs/${encodeURIComponent(run)}/steps/${LAST_STEP}`),
    enabled: summary.isSuccess && listed === null && requested === null,
  });
  const probed = probe.data?.steps.at(-1) ?? null;
  const latest = listed ?? probed;
  const step = requested !== null ? Number(requested) : latest;
  const view = useQuery({
    queryKey: ["step", run, step],
    queryFn: () => get<StepView>(`runs/${encodeURIComponent(run)}/steps/${step}`),
    enabled: step !== null && Number.isFinite(step),
  });
  const steps = view.data?.steps ?? [];
  const position = step === null ? -1 : steps.indexOf(step);
  return (
    <div className="mx-auto max-w-6xl">
      <div className="flex flex-wrap items-center gap-4 border-b border-slate-200 bg-white px-4 py-3">
        <h1 className="font-mono text-sm text-slate-900">{run}</h1>
        {steps.length ? (
          <label className="flex items-center gap-2 text-xs text-slate-600">
            Step
            <input
              type="range"
              aria-label="Step"
              min={0}
              max={steps.length - 1}
              value={Math.max(position, 0)}
              onChange={(event) => setParams({ step: String(steps[Number(event.target.value)]) })}
            />
            <span className="font-mono text-slate-900" data-testid="current-step">
              {step}
            </span>
            <span>of {steps[steps.length - 1]}</span>
          </label>
        ) : null}
        {view.data ? <span className="text-xs text-slate-500">at {formatMoment(view.data.at)}</span> : null}
      </div>
      {summary.isPending || view.isPending ? <Loading label="Loading run" /> : null}
      {summary.error ? <ErrorNote error={summary.error} /> : null}
      {view.error ? <ErrorNote error={view.error} /> : null}
      {summary.data && latest === null && requested === null && !probe.isPending ? (
        <Empty>This run has no numbered steps.</Empty>
      ) : null}
      {view.data ? (
        <div className="grid gap-3 py-3 lg:grid-cols-2">
          <section className="bg-white">
            <SectionTitle aside={`${view.data.reads.length}`}>What the agent read at this step</SectionTitle>
            {view.data.reads.length === 0 ? <Empty>No reads at this step.</Empty> : null}
            {view.data.reads.map((read) => (
              <div key={read.id} className="border-b border-slate-100">
                <p className="px-4 pt-2 text-xs text-slate-500">
                  “{read.query}” · {read.facts.length} fact{read.facts.length === 1 ? "" : "s"} returned
                  {read.missing_fact_ids.length ? ` · ${read.missing_fact_ids.length} since erased` : ""}
                </p>
                <ul>
                  {read.facts.map((fact) => (
                    <FactRow key={fact.id} fact={fact} />
                  ))}
                </ul>
              </div>
            ))}
          </section>
          <section className="bg-white">
            <SectionTitle aside={`${view.data.operations.length}`}>What the agent wrote at this step</SectionTitle>
            {view.data.operations.length === 0 ? <Empty>No writes at this step.</Empty> : null}
            <ul>
              {view.data.operations.map((operation) => (
                <OperationRow key={operation.id} operation={operation} />
              ))}
            </ul>
          </section>
          <section className="bg-white">
            <SectionTitle aside={`+${view.data.added.length} −${view.data.removed.length}`}>
              Changed since the previous step
            </SectionTitle>
            {view.data.added.length + view.data.removed.length === 0 ? <Empty>No change.</Empty> : null}
            <ul>
              {view.data.added.map((fact) => (
                <FactRow key={fact.id} fact={fact} highlight="added" />
              ))}
              {view.data.removed.map((fact) => (
                <FactRow key={fact.id} fact={fact} highlight="removed" />
              ))}
            </ul>
          </section>
          <section className="bg-white">
            <SectionTitle aside={`${view.data.known.length}`}>Everything the store believed at this step</SectionTitle>
            <ul className="max-h-[32rem] overflow-y-auto">
              {view.data.known.map((fact) => (
                <FactRow key={fact.id} fact={fact} />
              ))}
            </ul>
          </section>
        </div>
      ) : null}
    </div>
  );
}
