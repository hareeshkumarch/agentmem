"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Empty, ErrorNote, Loading, SectionTitle } from "@/components/states";
import { Button, ConfirmButton, Notice } from "@/components/ui";
import { get, post, scopeBody, scopeQuery } from "@/lib/api";
import { useScope } from "@/lib/scope";
import type { DistinctResult, EntityCandidate, MergeResult, SplitResult } from "@/lib/types";

export function EntityReview() {
  const scope = useScope();
  const client = useQueryClient();
  const [merged, setMerged] = useState<MergeResult | null>(null);
  const [split, setSplit] = useState<SplitResult | null>(null);
  const [apart, setApart] = useState<DistinctResult | null>(null);
  const candidates = useQuery({
    queryKey: ["entity-candidates", scope],
    queryFn: () => get<EntityCandidate[]>("entity-candidates", scopeQuery(scope)),
  });
  const merge = useMutation({
    mutationFn: (pair: EntityCandidate) =>
      post<MergeResult>(`entities/${pair.entity.id}/merge`, { scope: scopeBody(scope), into: pair.candidate.id }),
    onSuccess: (result) => {
      setMerged(result);
      setSplit(null);
      void client.invalidateQueries();
    },
  });
  const keepApart = useMutation({
    mutationFn: (pair: EntityCandidate) =>
      post<DistinctResult>("entity-candidates/keep-apart", {
        scope: scopeBody(scope),
        entity_id: pair.entity.id,
        candidate_id: pair.candidate.id,
      }),
    onSuccess: (result) => {
      setApart(result);
      setMerged(null);
      void client.invalidateQueries();
    },
  });
  const undo = useMutation({
    mutationFn: (operationId: string) => post<SplitResult>(`merges/${operationId}/split`, {}),
    onSuccess: (result) => {
      setSplit(result);
      setMerged(null);
      void client.invalidateQueries();
    },
  });
  return (
    <div className="mx-auto max-w-6xl bg-white">
      <SectionTitle aside="Names the store was not sure enough to join">Possible duplicates</SectionTitle>
      {merged ? (
        <Notice tone="ok">
          Merged {merged.source.name} into {merged.target.name}: {merged.moved_facts} fact(s) moved.{" "}
          <Button onClick={() => undo.mutate(merged.operation_id)} disabled={undo.isPending}>
            Undo merge
          </Button>
        </Notice>
      ) : null}
      {split ? (
        <Notice tone="ok">
          Restored {split.restored.name} with {split.moved_facts} fact(s).
        </Notice>
      ) : null}
      {apart ? (
        <Notice tone="ok">
          Kept {apart.entity.name} and {apart.candidate.name} apart.
        </Notice>
      ) : null}
      {keepApart.error ? <ErrorNote error={keepApart.error} /> : null}
      {merge.error ? <ErrorNote error={merge.error} /> : null}
      {undo.error ? <ErrorNote error={undo.error} /> : null}
      {candidates.isPending ? <Loading label="Loading candidates" /> : null}
      {candidates.error ? <ErrorNote error={candidates.error} /> : null}
      {candidates.data && candidates.data.length === 0 ? <Empty>No possible duplicates in this scope.</Empty> : null}
      <ul>
        {candidates.data?.map((pair) => (
          <li
            key={`${pair.entity.id}-${pair.candidate.id}`}
            className="flex items-center justify-between gap-4 border-b border-slate-100 px-4 py-2"
          >
            <div className="text-sm text-slate-900">
              <span className="font-medium">{pair.entity.name}</span>
              <span className="mx-2 text-slate-400">may be</span>
              <span className="font-medium">{pair.candidate.name}</span>
              <span className="ml-3 text-xs text-slate-500">
                {pair.method} {pair.score.toFixed(2)}
              </span>
            </div>
            <span className="inline-flex items-center gap-2">
              <ConfirmButton
                label="Keep apart"
                confirmLabel="They are different"
                tone="default"
                disabled={keepApart.isPending}
                onConfirm={() => keepApart.mutate(pair)}
              />
              <ConfirmButton
                label="Merge"
                confirmLabel={`Merge into ${pair.candidate.name}`}
                tone="primary"
                disabled={merge.isPending}
                onConfirm={() => merge.mutate(pair)}
              />
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
