"use client";

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useMemo, useState } from "react";

import { FactRow } from "@/components/fact-row";
import { Empty, ErrorNote, Loading, SectionTitle } from "@/components/states";
import { Button } from "@/components/ui";
import { get, scopeQuery } from "@/lib/api";
import { formatDate, toIsoAtUtcMidnight } from "@/lib/format";
import { useScope, useScopeHref, useSetParams } from "@/lib/scope";
import type { Fact } from "@/lib/types";

const PAGE = 500;
const BASELINE_LIMIT = 1000;

type Diff = "added" | "removed" | "changed";
type Row = { fact: Fact; diff?: Diff };

function slotKey(fact: Fact): string {
  return fact.cardinality === "one"
    ? `${fact.subject.id}|${fact.predicate}`
    : `${fact.subject.id}|${fact.predicate}|${fact.object.display.toLowerCase()}`;
}

export function compareFacts(current: Fact[], baseline: Fact[]): { rows: Row[]; removed: Fact[] } {
  const before = new Map(baseline.map((fact) => [slotKey(fact), fact]));
  const seen = new Set<string>();
  const rows = current.map((fact): Row => {
    const key = slotKey(fact);
    seen.add(key);
    const old = before.get(key);
    if (!old) return { fact, diff: "added" };
    if (old.object.display !== fact.object.display || old.display_status !== fact.display_status) {
      return { fact, diff: "changed" };
    }
    return { fact };
  });
  const removed = baseline.filter((fact) => !seen.has(slotKey(fact)));
  return { rows, removed };
}

function groupBySubject<T extends { fact: Fact }>(rows: T[]): [string, T[]][] {
  const groups = new Map<string, T[]>();
  for (const row of rows) {
    const name = row.fact.subject.name;
    groups.set(name, [...(groups.get(name) ?? []), row]);
  }
  return [...groups.entries()].sort(([left], [right]) => left.localeCompare(right));
}

export function MemoryExplorer() {
  const scope = useScope();
  const params = useSearchParams();
  const setParams = useSetParams();
  const href = useScopeHref();
  const [filter, setFilter] = useState("");
  const [disputedOnly, setDisputedOnly] = useState(false);
  const asOfDay = params.get("as_of") ?? "";
  const compareDay = params.get("compare") ?? "";
  const asOf = toIsoAtUtcMidnight(asOfDay);
  const compareAt = toIsoAtUtcMidnight(compareDay);

  const facts = useInfiniteQuery({
    queryKey: ["facts", scope, asOf],
    queryFn: ({ pageParam }) => get<Fact[]>("facts", { ...scopeQuery(scope), as_of: asOf, limit: PAGE, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => (last.length < PAGE ? undefined : pages.length * PAGE),
  });
  const baseline = useQuery({
    queryKey: ["facts", scope, compareAt, "baseline"],
    queryFn: () => get<Fact[]>("facts", { ...scopeQuery(scope), as_of: compareAt, limit: BASELINE_LIMIT }),
    enabled: Boolean(compareAt),
  });
  const loaded = useMemo(() => facts.data?.pages.flat() ?? [], [facts.data]);
  const partial = Boolean(facts.hasNextPage) || (baseline.data?.length ?? 0) >= BASELINE_LIMIT;

  const view = useMemo(() => {
    const current = loaded;
    const comparison: { rows: Row[]; removed: Fact[] } =
      compareAt && baseline.data ? compareFacts(current, baseline.data) : { rows: current.map((fact) => ({ fact })), removed: [] };
    const needle = filter.trim().toLowerCase();
    const keep = (fact: Fact) =>
      (!disputedOnly || fact.display_status === "contested") &&
      (!needle ||
        fact.statement.toLowerCase().includes(needle) ||
        fact.predicate.includes(needle) ||
        fact.subject.name.toLowerCase().includes(needle));
    return {
      groups: groupBySubject(comparison.rows.filter((row) => keep(row.fact))),
      removed: comparison.removed.filter(keep),
      changes: comparison.rows.filter((row) => row.diff).length + comparison.removed.length,
      disputed: current.filter((fact) => fact.display_status === "contested").length,
    };
  }, [loaded, baseline.data, compareAt, filter, disputedOnly]);

  return (
    <div className="mx-auto max-w-6xl">
      <div className="flex flex-wrap items-end gap-4 border-b border-slate-200 bg-white px-4 py-3">
        <label className="flex flex-col text-xs text-slate-600">
          Filter
          <input
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            placeholder="statement, predicate or name"
            className="mt-1 w-64 rounded border border-slate-300 px-2 py-1 text-sm"
          />
        </label>
        <label className="flex flex-col text-xs text-slate-600">
          As of (end of day, UTC)
          <input
            type="date"
            aria-label="As of"
            value={asOfDay}
            onChange={(event) => setParams({ as_of: event.target.value || undefined })}
            className="mt-1 rounded border border-slate-300 px-2 py-1 text-sm"
          />
        </label>
        <label className="flex flex-col text-xs text-slate-600">
          Compare with
          <input
            type="date"
            aria-label="Compare with"
            value={compareDay}
            onChange={(event) => setParams({ compare: event.target.value || undefined })}
            className="mt-1 rounded border border-slate-300 px-2 py-1 text-sm"
          />
        </label>
        <label className="flex items-center gap-1 pb-1 text-xs text-slate-600">
          <input type="checkbox" checked={disputedOnly} onChange={(event) => setDisputedOnly(event.target.checked)} />
          Only disputed ({view.disputed})
        </label>
        {compareAt ? (
          <p className="text-xs text-slate-600" data-testid="change-count">
            {view.changes} change{view.changes === 1 ? "" : "s"} between {formatDate(compareAt)} and{" "}
            {asOf ? formatDate(asOf) : "now"}
          </p>
        ) : null}
      </div>
      {facts.isPending ? <Loading label="Loading memory" /> : null}
      {partial ? (
        <div role="status" className="m-4 rounded border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">
          Showing the first {loaded.length.toLocaleString()} facts. The filter{compareAt ? ", the disputed count and the comparison" : " and the disputed count"} only cover
          what is loaded{compareAt && (baseline.data?.length ?? 0) >= BASELINE_LIMIT ? `, and the comparison date has more than ${BASELINE_LIMIT.toLocaleString()} facts` : ""}.
        </div>
      ) : null}
      {facts.error ? <ErrorNote error={facts.error} /> : null}
      {baseline.error ? <ErrorNote error={baseline.error} /> : null}
      {facts.data && view.groups.length === 0 && view.removed.length === 0 ? (
        <Empty>No facts {asOf ? `were valid on ${formatDate(asOf)}` : "are current"} in this scope.</Empty>
      ) : null}
      {view.groups.map(([name, rows]) => (
        <section key={name} className="mt-3 bg-white">
          <SectionTitle aside={<Link href={href(`/entities/${rows[0]?.fact.subject.id}`)}>timeline</Link>}>{name}</SectionTitle>
          <ul>
            {rows.map((row) => (
              <FactRow key={row.fact.id} fact={row.fact} highlight={row.diff} />
            ))}
          </ul>
        </section>
      ))}
      {view.removed.length ? (
        <section className="mt-3 bg-white">
          <SectionTitle>No longer valid since {formatDate(compareAt)}</SectionTitle>
          <ul>
            {view.removed.map((fact) => (
              <FactRow key={fact.id} fact={fact} highlight="removed" />
            ))}
          </ul>
        </section>
      ) : null}
      {facts.hasNextPage ? (
        <div className="px-4 py-3">
          <Button onClick={() => void facts.fetchNextPage()} disabled={facts.isFetchingNextPage}>
            {facts.isFetchingNextPage ? "Loading…" : `Load ${PAGE} more facts`}
          </Button>
        </div>
      ) : null}
    </div>
  );
}
