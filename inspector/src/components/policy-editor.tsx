"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ErrorNote, Loading, SectionTitle } from "@/components/states";
import { Button, Field, inputClass } from "@/components/ui";
import { get, put } from "@/lib/api";
import { formatMoment } from "@/lib/format";
import type { AdmissionPolicy, PolicyView } from "@/lib/types";

function names(text: string): string[] {
  return text
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

export function PolicyEditor() {
  const current = useQuery({ queryKey: ["policy"], queryFn: () => get<PolicyView>("policy") });
  const versions = useQuery({ queryKey: ["policy", "versions"], queryFn: () => get<PolicyView[]>("policy/versions") });
  return (
    <div className="mx-auto max-w-6xl">
      <section className="bg-white">
        <SectionTitle aside={current.data ? `version ${current.data.version}` : undefined}>What this project remembers</SectionTitle>
        {current.isPending ? <Loading label="Loading policy" /> : null}
        {current.error ? <ErrorNote error={current.error} /> : null}
        {current.data ? <PolicyForm key={current.data.version} initial={current.data.policy} /> : null}
      </section>
      <section className="mt-3 bg-white">
        <SectionTitle>Earlier versions</SectionTitle>
        <ul>
          {versions.data?.map((view) => (
            <li key={view.version} className="border-b border-slate-100 px-4 py-2 text-xs text-slate-600">
              <span className="font-mono text-slate-900">v{view.version}</span> by {view.actor} at {formatMoment(view.created_at)} ·{" "}
              <code>{JSON.stringify(view.policy)}</code>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}

function PolicyForm({ initial }: { initial: AdmissionPolicy }) {
  const client = useQueryClient();
  const [minConfidence, setMinConfidence] = useState(initial.min_confidence === null ? "" : String(initial.min_confidence));
  const [inferred, setInferred] = useState(
    initial.store_inferred === null ? "default" : initial.store_inferred ? "keep" : "drop",
  );
  const [allowed, setAllowed] = useState(initial.allowed_predicates?.join(", ") ?? "");
  const [blocked, setBlocked] = useState(initial.blocked_predicates.join(", "));
  const [allowNew, setAllowNew] = useState(initial.allow_new_predicates);
  const [maxClaims, setMaxClaims] = useState(
    initial.max_claims_per_episode === null ? "" : String(initial.max_claims_per_episode),
  );
  const save = useMutation({
    mutationFn: () => {
      const body: AdmissionPolicy = {
        min_confidence: minConfidence ? Number(minConfidence) : null,
        store_inferred: inferred === "default" ? null : inferred === "keep",
        allowed_predicates: allowed.trim() ? names(allowed) : null,
        blocked_predicates: names(blocked),
        allow_new_predicates: allowNew,
        max_claims_per_episode: maxClaims ? Number(maxClaims) : null,
      };
      return put<PolicyView>("policy", body);
    },
    onSuccess: () => void client.invalidateQueries({ queryKey: ["policy"] }),
  });
  return (
    <>
      {save.error ? <ErrorNote error={save.error} /> : null}
      <form
        className="grid gap-4 px-4 py-3 sm:grid-cols-2"
        onSubmit={(event) => {
          event.preventDefault();
          save.mutate();
        }}
      >
        <Field label="Lowest confidence to keep (blank uses the server default for extraction)">
          <input aria-label="Minimum confidence" type="number" min={0} max={1} step={0.05} value={minConfidence} onChange={(event) => setMinConfidence(event.target.value)} className={inputClass} />
        </Field>
        <Field label="Facts the model inferred">
          <select aria-label="Inferred facts" value={inferred} onChange={(event) => setInferred(event.target.value)} className={inputClass}>
            <option value="default">server default</option>
            <option value="keep">keep</option>
            <option value="drop">drop</option>
          </select>
        </Field>
        <Field label="Only these predicates (comma separated, blank allows all)">
          <input aria-label="Allowed predicates" value={allowed} onChange={(event) => setAllowed(event.target.value)} className={inputClass} />
        </Field>
        <Field label="Never these predicates">
          <input aria-label="Blocked predicates" value={blocked} onChange={(event) => setBlocked(event.target.value)} className={inputClass} />
        </Field>
        <Field label="Most claims kept per episode (blank for no limit)">
          <input aria-label="Claims per episode" type="number" min={0} value={maxClaims} onChange={(event) => setMaxClaims(event.target.value)} className={inputClass} />
        </Field>
        <label className="flex items-center gap-2 text-sm text-slate-700">
          <input type="checkbox" checked={allowNew} onChange={(event) => setAllowNew(event.target.checked)} />
          Let extraction create new predicates
        </label>
        <div>
          <Button type="submit" tone="primary" disabled={save.isPending}>
            Save new version
          </Button>
        </div>
      </form>
    </>
  );
}
