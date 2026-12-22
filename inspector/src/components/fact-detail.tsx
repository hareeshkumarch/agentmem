"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";

import { OperationRow } from "@/components/operation-row";
import { Empty, ErrorNote, Loading, SectionTitle } from "@/components/states";
import { StatusBadge } from "@/components/status-badge";
import { DualTimeChart } from "@/components/time-chart";
import { Button, ConfirmButton, Field, Notice, inputClass } from "@/components/ui";
import { get, post, scopeBody, scopeQuery } from "@/lib/api";
import { formatMoment, validRange } from "@/lib/format";
import { useScope, useScopeHref } from "@/lib/scope";
import type { FactHistory, FactProvenance, WriteResult } from "@/lib/types";

export function FactDetail() {
  const { factId } = useParams<{ factId: string }>();
  const scope = useScope();
  const href = useScopeHref();
  const router = useRouter();
  const client = useQueryClient();
  const [newValue, setNewValue] = useState("");
  const [asEntity, setAsEntity] = useState(true);
  const [reason, setReason] = useState("");
  const [done, setDone] = useState<string | null>(null);

  const provenance = useQuery({
    queryKey: ["provenance", factId, scope],
    queryFn: () => get<FactProvenance>(`facts/${factId}/provenance`, scopeQuery(scope)),
  });
  const history = useQuery({
    queryKey: ["history", factId, scope],
    queryFn: () => get<FactHistory>(`facts/${factId}/history`, scopeQuery(scope)),
  });
  const afterWrite = (message: string) => (result: WriteResult) => {
    setDone(message);
    void client.invalidateQueries();
    const next = result.changes[0]?.result_fact_id;
    if (next && next !== factId) router.push(href(`/facts/${next}`));
  };
  const correct = useMutation({
    mutationFn: () =>
      post<WriteResult>(`facts/${factId}/correct`, {
        scope: scopeBody(scope),
        correction: { object: asEntity ? { entity: newValue.trim() } : { value: newValue.trim() }, source_kind: "manual" },
      }),
    onSuccess: afterWrite("Corrected. The old value is kept in the history as retracted."),
  });
  const retract = useMutation({
    mutationFn: () =>
      post<WriteResult>(`facts/${factId}/retract`, {
        scope: scopeBody(scope),
        retraction: { reason: reason.trim(), source_kind: "manual" },
      }),
    onSuccess: afterWrite("Retracted. Searches no longer return this fact."),
  });
  const publish = useMutation({
    mutationFn: (to: "user" | "project") => post<WriteResult>(`facts/${factId}/publish`, { scope: scopeBody(scope), to }),
    onSuccess: afterWrite("Published to the shared scope."),
  });
  const [now] = useState(() => Date.now());
  const origin = provenance.data;
  const fact = origin?.fact;
  const busy = correct.isPending || retract.isPending || publish.isPending;
  const current = fact && fact.superseded_at === null && fact.status !== "retracted";

  return (
    <div className="mx-auto max-w-6xl">
      {provenance.isPending ? <Loading label="Loading fact" /> : null}
      {provenance.error ? <ErrorNote error={provenance.error} /> : null}
      {done ? <Notice tone="ok">{done}</Notice> : null}
      {[correct.error, retract.error, publish.error].map((error, index) => (error ? <ErrorNote key={index} error={error} /> : null))}
      {fact && origin ? (
        <>
          <section className="bg-white">
            <div className="flex items-start justify-between gap-4 px-4 py-3">
              <div>
                <h1 className="text-lg text-slate-900">{fact.statement}</h1>
                <p className="mt-1 flex flex-wrap gap-x-3 text-xs text-slate-500">
                  <span className="font-mono">{fact.predicate}</span>
                  <span>{validRange(fact.valid_from, fact.valid_to)}</span>
                  <span>confidence {fact.confidence.toFixed(2)}</span>
                  <span>trust {fact.trust}</span>
                  <span>{fact.origin}</span>
                  <span>recorded {formatMoment(fact.recorded_at)}</span>
                  <Link href={href(`/entities/${fact.subject.id}`)} className="hover:underline">
                    timeline of {fact.subject.name}
                  </Link>
                  {fact.object.entity ? (
                    <Link href={href(`/entities/${fact.object.entity.id}`)} className="hover:underline">
                      timeline of {fact.object.entity.name}
                    </Link>
                  ) : null}
                  <Link href={href("/erase", { target: "fact", id: fact.id })} className="text-rose-700 hover:underline">
                    erase this fact
                  </Link>
                </p>
              </div>
              <StatusBadge status={fact.display_status} />
            </div>
            {current ? (
              <div className="flex flex-wrap items-end gap-4 border-t border-slate-100 px-4 py-3">
                <Field label="Correct the value">
                  <span className="flex items-center gap-2">
                    <input
                      aria-label="New value"
                      value={newValue}
                      onChange={(event) => setNewValue(event.target.value)}
                      className={inputClass}
                    />
                    <label className="flex items-center gap-1 text-xs">
                      <input type="checkbox" checked={asEntity} onChange={(event) => setAsEntity(event.target.checked)} />
                      entity
                    </label>
                    <ConfirmButton
                      label="Correct"
                      confirmLabel="Confirm correction"
                      tone="primary"
                      disabled={busy || !newValue.trim()}
                      onConfirm={() => correct.mutate()}
                    />
                  </span>
                </Field>
                <Field label="Retract (wrong from the start)">
                  <span className="flex items-center gap-2">
                    <input
                      aria-label="Reason"
                      placeholder="reason"
                      value={reason}
                      onChange={(event) => setReason(event.target.value)}
                      className={inputClass}
                    />
                    <ConfirmButton label="Retract" confirmLabel="Confirm retract" disabled={busy} onConfirm={() => retract.mutate()} />
                  </span>
                </Field>
                <Field label="Share with siblings">
                  <span className="flex gap-2">
                    <Button disabled={busy} onClick={() => publish.mutate("user")}>
                      Publish to user
                    </Button>
                    <Button disabled={busy} onClick={() => publish.mutate("project")}>
                      Publish to project
                    </Button>
                  </span>
                </Field>
              </div>
            ) : null}
          </section>
          <section className="mt-3 bg-white">
            <SectionTitle aside={`${history.data?.versions.length ?? 0} versions`}>Valid time and recorded time</SectionTitle>
            {history.isPending ? <Loading label="Loading history" /> : null}
            {history.error ? <ErrorNote error={history.error} /> : null}
            {history.data ? <DualTimeChart facts={history.data.versions} now={now} /> : null}
            {history.data?.tombstones.length ? (
              <p className="px-4 pb-3 text-xs text-slate-500">
                {history.data.tombstones.length} version(s) of this fact were erased; only their tombstones remain.
              </p>
            ) : null}
          </section>
          <div className="grid gap-3 py-3 lg:grid-cols-2">
            <section className="bg-white">
              <SectionTitle>Where it came from</SectionTitle>
              {origin.sources.length === 0 ? <Empty>No source episodes remain.</Empty> : null}
              <ul>
                {origin.sources.map((source) => (
                  <li key={`${source.episode_id}-${source.span_start}`} className="border-b border-slate-100 px-4 py-2 text-sm">
                    <p className="text-slate-900">
                      {source.redacted ? <span className="text-slate-400">[redacted] </span> : null}
                      {source.excerpt ?? "(no excerpt)"}
                    </p>
                    <p className="mt-0.5 flex flex-wrap gap-x-3 text-xs text-slate-500">
                      <span>{source.kind}</span>
                      {source.author ? <span>by {source.author}</span> : null}
                      <span>{formatMoment(source.occurred_at)}</span>
                      <span className="font-mono">{source.extractor_version}</span>
                      {source.run_id ? (
                        <Link href={href(`/runs/${encodeURIComponent(source.run_id)}`, { step: source.step === null ? undefined : String(source.step) })} className="hover:underline">
                          {source.run_id}
                          {source.step !== null ? ` step ${source.step}` : ""}
                        </Link>
                      ) : null}
                    </p>
                  </li>
                ))}
              </ul>
            </section>
            <section className="bg-white">
              <SectionTitle>Decisions about this fact</SectionTitle>
              {history.data && history.data.operations.length === 0 ? <Empty>No logged decisions.</Empty> : null}
              <ul>
                {(history.data?.operations ?? origin.operations).map((operation) => (
                  <OperationRow key={operation.id} operation={operation} />
                ))}
              </ul>
            </section>
          </div>
        </>
      ) : null}
    </div>
  );
}
