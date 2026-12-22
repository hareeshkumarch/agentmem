"use client";

import { useQuery } from "@tanstack/react-query";
import { useParams } from "next/navigation";
import { useState } from "react";

import { EntityTools } from "@/components/entity-tools";
import { FactRow } from "@/components/fact-row";
import { Empty, ErrorNote, Loading, SectionTitle } from "@/components/states";
import { DualTimeChart } from "@/components/time-chart";
import { get, scopeQuery } from "@/lib/api";
import { formatMoment } from "@/lib/format";
import { useScope } from "@/lib/scope";
import type { EntityTimeline as Timeline, Fact } from "@/lib/types";

function byPredicate(facts: Fact[]): [string, Fact[]][] {
  const groups = new Map<string, Fact[]>();
  for (const fact of facts) groups.set(fact.predicate, [...(groups.get(fact.predicate) ?? []), fact]);
  return [...groups.entries()].sort(([left], [right]) => left.localeCompare(right));
}

export function EntityTimeline() {
  const { entityId } = useParams<{ entityId: string }>();
  const scope = useScope();
  const [now] = useState(() => Date.now());
  const timeline = useQuery({
    queryKey: ["timeline", entityId, scope],
    queryFn: () => get<Timeline>(`entities/${entityId}/timeline`, scopeQuery(scope)),
  });
  return (
    <div className="mx-auto max-w-6xl">
      {timeline.isPending ? <Loading label="Loading timeline" /> : null}
      {timeline.error ? <ErrorNote error={timeline.error} /> : null}
      {timeline.data ? (
        <>
          <h1 className="bg-white px-4 py-3 text-lg text-slate-900">{timeline.data.entity.name}</h1>
          <EntityTools entityId={entityId} />
          {timeline.data.facts.length === 0 ? <Empty>No facts about this entity in this scope.</Empty> : null}
          {byPredicate(timeline.data.facts).map(([predicate, facts]) => (
            <section key={predicate} className="mt-3 bg-white">
              <SectionTitle aside={`${facts.length} version${facts.length === 1 ? "" : "s"}`}>{predicate}</SectionTitle>
              <DualTimeChart facts={facts} now={now} />
              <ul>
                {facts.map((fact) => (
                  <FactRow key={fact.id} fact={fact} />
                ))}
              </ul>
            </section>
          ))}
          {timeline.data.tombstones.length ? (
            <section className="mt-3 bg-white">
              <SectionTitle>Erased</SectionTitle>
              <ul>
                {timeline.data.tombstones.map((tombstone) => (
                  <li key={tombstone.id} className="border-b border-dashed border-slate-200 px-4 py-2 text-xs text-slate-500">
                    {tombstone.predicate ?? tombstone.target_kind} erased {formatMoment(tombstone.erased_at)}
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
        </>
      ) : null}
    </div>
  );
}
