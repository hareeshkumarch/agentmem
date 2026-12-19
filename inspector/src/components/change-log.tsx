"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import { useSearchParams } from "next/navigation";

import { OperationRow } from "@/components/operation-row";
import { Empty, ErrorNote, Loading } from "@/components/states";
import { Button, Field, inputClass } from "@/components/ui";
import { get } from "@/lib/api";
import { useSetParams } from "@/lib/scope";
import type { Operation } from "@/lib/types";

const PAGE = 100;

export function ChangeLog() {
  const params = useSearchParams();
  const setParams = useSetParams();
  const kind = params.get("kind") ?? "";
  const run = params.get("run") ?? "";
  const log = useInfiniteQuery({
    queryKey: ["operations", kind, run],
    initialPageParam: undefined as number | undefined,
    queryFn: ({ pageParam }) =>
      get<Operation[]>("operations", { kind: kind || undefined, run_id: run || undefined, before_seq: pageParam, limit: PAGE }),
    getNextPageParam: (last) => (last.length === PAGE ? last[last.length - 1]?.seq : undefined),
  });
  const operations = log.data?.pages.flat() ?? [];
  return (
    <div className="mx-auto max-w-6xl bg-white">
      <div className="flex flex-wrap items-end gap-4 border-b border-slate-200 px-4 py-3">
        <Field label="Kind">
          <input
            aria-label="Kind"
            placeholder="e.g. supersede"
            defaultValue={kind}
            onBlur={(event) => setParams({ kind: event.target.value.trim() || undefined })}
            className={inputClass}
          />
        </Field>
        <Field label="Run">
          <input
            aria-label="Run"
            defaultValue={run}
            onBlur={(event) => setParams({ run: event.target.value.trim() || undefined })}
            className={inputClass}
          />
        </Field>
      </div>
      {log.isPending ? <Loading label="Loading change log" /> : null}
      {log.error ? <ErrorNote error={log.error} /> : null}
      {log.data && operations.length === 0 ? <Empty>No operations match.</Empty> : null}
      <ul>
        {operations.map((operation) => (
          <OperationRow key={operation.id} operation={operation} />
        ))}
      </ul>
      {log.hasNextPage ? (
        <div className="px-4 py-3">
          <Button onClick={() => void log.fetchNextPage()} disabled={log.isFetchingNextPage}>
            Older
          </Button>
        </div>
      ) : null}
    </div>
  );
}
