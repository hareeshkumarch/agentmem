"use client";

import { useMutation } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type FormEvent } from "react";

import { Empty, ErrorNote, SectionTitle } from "@/components/states";
import { StatusBadge } from "@/components/status-badge";
import { Button, Field, inputClass } from "@/components/ui";
import { post, scopeBody } from "@/lib/api";
import { toIsoAtUtcMidnight } from "@/lib/format";
import { useScope, useScopeHref } from "@/lib/scope";
import type { ContextResponse, SearchResponse } from "@/lib/types";

type Mode = "search" | "context";

export function AskMemory() {
  const scope = useScope();
  const href = useScopeHref();
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<Mode>("search");
  const [budget, setBudget] = useState("800");
  const [asOfDay, setAsOfDay] = useState("");
  const asOf = toIsoAtUtcMidnight(asOfDay);
  const time = asOf ? { as_of: asOf } : {};
  const search = useMutation({
    mutationFn: () => post<SearchResponse>("search", { scope: scopeBody(scope), query: query.trim(), time }),
  });
  const context = useMutation({
    mutationFn: () =>
      post<ContextResponse>("context", { scope: scopeBody(scope), query: query.trim(), time, token_budget: Number(budget) }),
  });
  const active = mode === "search" ? search : context;
  const budgetValid = Number.isInteger(Number(budget)) && Number(budget) >= 1;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!query.trim() || (mode === "context" && !budgetValid)) return;
    active.mutate();
  };
  const degraded = (mode === "search" ? search.data?.degraded : context.data?.degraded) ?? [];

  return (
    <div className="mx-auto max-w-6xl">
      <form onSubmit={submit} className="flex flex-wrap items-end gap-4 border-b border-slate-200 bg-white px-4 py-3">
        <Field label="Question the agent would ask">
          <input
            aria-label="Question"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="where does Hareesh live"
            className={`${inputClass} w-80`}
          />
        </Field>
        <fieldset className="flex flex-col gap-1 text-xs text-slate-600">
          <legend className="mb-1">Call</legend>
          <span className="flex gap-3 text-sm text-slate-900">
            {(["search", "context"] as const).map((option) => (
              <label key={option} className="flex items-center gap-1">
                <input type="radio" name="mode" checked={mode === option} onChange={() => setMode(option)} />
                {option}
              </label>
            ))}
          </span>
        </fieldset>
        {mode === "context" ? (
          <Field label="Token budget">
            <input
              aria-label="Token budget"
              inputMode="numeric"
              value={budget}
              onChange={(event) => setBudget(event.target.value)}
              className={`${inputClass} w-24`}
            />
          </Field>
        ) : null}
        <Field label="As of (end of day, UTC)">
          <input
            type="date"
            aria-label="Ask as of"
            value={asOfDay}
            onChange={(event) => setAsOfDay(event.target.value)}
            className={inputClass}
          />
        </Field>
        <Button type="submit" tone="primary" disabled={active.isPending || !query.trim() || (mode === "context" && !budgetValid)}>
          {active.isPending ? "Asking…" : "Ask"}
        </Button>
      </form>
      <p className="px-4 pt-2 text-xs text-slate-500">
        Runs the same call an agent makes, in the scope picked above. Each ask is recorded as a read, so it also shows under Runs.
      </p>
      {active.error ? <ErrorNote error={active.error} /> : null}
      {degraded.length ? (
        <div role="status" className="m-4 rounded border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">
          Answered without: {degraded.join(", ")}
        </div>
      ) : null}
      {mode === "search" && search.data ? (
        <section className="mt-3 bg-white" data-testid="search-results">
          <SectionTitle aside={`${search.data.hits.length} hits`}>Ranked results</SectionTitle>
          {search.data.hits.length === 0 ? <Empty>Nothing in this scope matched.</Empty> : null}
          <ol>
            {search.data.hits.map((hit, index) => (
              <li key={hit.fact.id} className="flex items-start gap-3 border-b border-slate-100 px-4 py-2">
                <span className="w-6 pt-0.5 text-right font-mono text-xs text-slate-400">{index + 1}</span>
                <div className="min-w-0 flex-1">
                  <Link href={href(`/facts/${hit.fact.id}`)} className="text-sm text-slate-900 hover:underline">
                    {hit.fact.statement}
                  </Link>
                  <div className="mt-0.5 flex flex-wrap gap-x-3 text-xs text-slate-500">
                    <span className="font-mono">score {hit.score.toFixed(4)}</span>
                    <span>found by {hit.matched_by.join(", ")}</span>
                    <span className="font-mono">{hit.fact.predicate}</span>
                  </div>
                </div>
                <StatusBadge status={hit.fact.display_status} />
              </li>
            ))}
          </ol>
        </section>
      ) : null}
      {mode === "context" && context.data ? (
        <section className="mt-3 bg-white" data-testid="context-result">
          <SectionTitle
            aside={`${context.data.tokens} of ${budget} tokens (${context.data.token_counter}) · ${context.data.facts.length} facts · ${context.data.omitted} left out`}
          >
            Context block the agent receives
          </SectionTitle>
          {context.data.text ? (
            <pre className="overflow-x-auto whitespace-pre-wrap px-4 py-3 font-mono text-xs text-slate-800">{context.data.text}</pre>
          ) : (
            <Empty>Nothing fit in this budget.</Empty>
          )}
        </section>
      ) : null}
    </div>
  );
}
