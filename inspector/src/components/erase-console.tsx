"use client";

import { useMutation } from "@tanstack/react-query";
import { useSearchParams } from "next/navigation";
import { useState } from "react";

import { ErrorNote, SectionTitle } from "@/components/states";
import { Button, Field, Notice, inputClass } from "@/components/ui";
import { post, scopeBody } from "@/lib/api";
import { formatMoment } from "@/lib/format";
import { useScope } from "@/lib/scope";
import type { ErasePreview, EraseReport } from "@/lib/types";

type Target = "fact" | "entity" | "episode" | "text" | "scope";
const IDENTIFIER: Record<Target, string | null> = {
  fact: "fact_id",
  entity: "entity_id",
  episode: "episode_id",
  text: "text",
  scope: null,
};

function isTarget(value: string | null): value is Target {
  return value !== null && value in IDENTIFIER;
}

export function EraseConsole() {
  const scope = useScope();
  const params = useSearchParams();
  const requested = params.get("target");
  const [target, setTarget] = useState<Target>(isTarget(requested) ? requested : "fact");
  const [identifier, setIdentifier] = useState(params.get("id") ?? "");
  const [reason, setReason] = useState("");
  const [typed, setTyped] = useState("");
  const body = () => {
    const key = IDENTIFIER[target];
    return { scope: scopeBody(scope), target, reason, ...(key ? { [key]: identifier.trim() } : {}) };
  };
  const preview = useMutation({ mutationFn: () => post<ErasePreview>("erase/preview", body()) });
  const erase = useMutation({ mutationFn: () => post<EraseReport>("erase", body()) });
  const plan = preview.data;
  const report = erase.data;
  return (
    <div className="mx-auto max-w-6xl">
      <section className="bg-white">
        <SectionTitle>Erase from memory</SectionTitle>
        <div className="flex flex-wrap items-end gap-4 px-4 py-3">
          <Field label="What to erase">
            <select
              aria-label="Target"
              value={target}
              onChange={(event) => {
                setTarget(event.target.value as Target);
                preview.reset();
                erase.reset();
              }}
              className={inputClass}
            >
              <option value="fact">a fact and its history</option>
              <option value="entity">an entity and its facts</option>
              <option value="episode">an episode</option>
              <option value="text">every mention of a text</option>
              <option value="scope">the whole selected scope</option>
            </select>
          </Field>
          {IDENTIFIER[target] ? (
            <Field label={target === "text" ? "Text" : "Id"}>
              <input
                aria-label="Identifier"
                value={identifier}
                onChange={(event) => {
                  setIdentifier(event.target.value);
                  preview.reset();
                }}
                className={`${inputClass} w-80`}
              />
            </Field>
          ) : null}
          <Field label="Reason">
            <input aria-label="Reason" value={reason} onChange={(event) => setReason(event.target.value)} className={inputClass} />
          </Field>
          <Button onClick={() => preview.mutate()} disabled={preview.isPending || (Boolean(IDENTIFIER[target]) && !identifier.trim())}>
            Preview
          </Button>
        </div>
      </section>
      {preview.error ? <ErrorNote error={preview.error} /> : null}
      {erase.error ? <ErrorNote error={erase.error} /> : null}
      {plan && !report ? (
        <section className="mt-3 bg-white" data-testid="erase-plan">
          <SectionTitle>Plan for {plan.target}</SectionTitle>
          <ul className="px-4 py-3 text-sm text-slate-800">
            <li>{plan.facts.length} fact version(s) deleted</li>
            <li>{plan.entities.filter((entity) => entity.orphaned).length} orphaned entity(ies) deleted</li>
            <li>
              {plan.episodes.filter((episode) => episode.action === "delete").length} episode(s) deleted,{" "}
              {plan.episodes.filter((episode) => episode.action !== "delete").length} redacted
            </li>
            <li>{plan.reads_to_redact} read log entry(ies) scrubbed</li>
            <li>{plan.probe_count} verification probe(s) will run afterwards</li>
          </ul>
          <ul className="max-h-60 overflow-y-auto border-t border-slate-100">
            {plan.facts.map((fact) => (
              <li key={fact.id} className="px-4 py-1 text-xs text-slate-600">
                {fact.statement}
              </li>
            ))}
          </ul>
          <div className="px-4 py-2 text-xs text-slate-500">
            {plan.limitations.map((line) => (
              <p key={line}>{line}</p>
            ))}
          </div>
          <div className="flex items-end gap-3 border-t border-slate-100 px-4 py-3">
            <Field label='Type "erase" to confirm. This cannot be undone.'>
              <input aria-label="Confirm erase" value={typed} onChange={(event) => setTyped(event.target.value)} className={inputClass} />
            </Field>
            <Button tone="danger" disabled={typed !== "erase" || erase.isPending} onClick={() => erase.mutate()}>
              Erase now
            </Button>
          </div>
        </section>
      ) : null}
      {report ? (
        <section className="mt-3 bg-white" data-testid="erase-report">
          <Notice tone={report.verified ? "ok" : "warn"}>
            {report.verified
              ? `Erased and verified at ${formatMoment(report.erased_at)}. No probe found the content anywhere it should be gone.`
              : "Erased, but verification found leftovers. Check the probes below."}
          </Notice>
          <SectionTitle>Report {report.erasure_id}</SectionTitle>
          <dl className="grid grid-cols-2 gap-x-6 gap-y-1 px-4 py-3 text-sm">
            {Object.entries(report.deleted).map(([name, count]) => (
              <div key={`d-${name}`} className="flex justify-between">
                <dt className="text-slate-500">deleted {name}</dt>
                <dd>{count}</dd>
              </div>
            ))}
            {Object.entries(report.redacted).map(([name, count]) => (
              <div key={`r-${name}`} className="flex justify-between">
                <dt className="text-slate-500">redacted {name}</dt>
                <dd>{count}</dd>
              </div>
            ))}
          </dl>
          <ul className="border-t border-slate-100 px-4 py-2 text-xs text-slate-600">
            {report.probes.map((probe) => (
              <li key={probe.probe_hash}>
                {probe.severity} probe from {probe.source}:{" "}
                {Object.values(probe.hits).reduce((sum, value) => sum + value, 0) + probe.vector_hits} hit(s)
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
