"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { FactRow } from "@/components/fact-row";
import { ErrorNote, SectionTitle } from "@/components/states";
import { Button, ConfirmButton, Field, inputClass, Notice } from "@/components/ui";
import { get, patch, post, remove, scopeBody, scopeQuery } from "@/lib/api";
import { useScope } from "@/lib/scope";
import type { Entity, EntityChange, EntityProfile } from "@/lib/types";

function RenameForm({ entity, onSave, pending }: { entity: Entity; onSave: (name: string, type: string) => void; pending: boolean }) {
  const [name, setName] = useState(entity.name);
  const [type, setType] = useState(entity.type ?? "");
  const nameChanged = name.trim() !== entity.name;
  const typeChanged = type.trim() !== "" && type.trim() !== (entity.type ?? "");
  const submit = (event: FormEvent) => {
    event.preventDefault();
    onSave(name.trim(), type.trim());
  };
  return (
    <form onSubmit={submit} className="flex flex-wrap items-end gap-3 px-4 py-3">
      <Field label="Name">
        <input className={inputClass} value={name} onChange={(event) => setName(event.target.value)} aria-label="Entity name" />
      </Field>
      <Field label="Type">
        <input className={inputClass} value={type} onChange={(event) => setType(event.target.value)} aria-label="Entity type" />
      </Field>
      <Button type="submit" tone="primary" disabled={pending || !(nameChanged || typeChanged) || !name.trim()}>
        Save
      </Button>
    </form>
  );
}

function AliasList({
  entity,
  onAdd,
  onRemove,
  pending,
}: {
  entity: Entity;
  onAdd: (alias: string) => void;
  onRemove: (alias: string) => void;
  pending: boolean;
}) {
  const [alias, setAlias] = useState("");
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!alias.trim()) return;
    onAdd(alias.trim());
    setAlias("");
  };
  return (
    <div className="px-4 py-3">
      <ul className="flex flex-wrap gap-2" aria-label="Also called">
        {entity.aliases.map((name) => (
          <li key={name} className="inline-flex items-center gap-2 rounded border border-slate-200 px-2 py-1 text-sm text-slate-800">
            {name}
            {name.toLocaleLowerCase() === entity.name.toLocaleLowerCase() ? null : (
              <ConfirmButton label="Remove" confirmLabel={`Remove ${name}`} disabled={pending} onConfirm={() => onRemove(name)} />
            )}
          </li>
        ))}
      </ul>
      <form onSubmit={submit} className="mt-3 flex items-end gap-3">
        <Field label="Add another name">
          <input className={inputClass} value={alias} onChange={(event) => setAlias(event.target.value)} aria-label="New alias" />
        </Field>
        <Button type="submit" disabled={pending || !alias.trim()}>
          Add name
        </Button>
      </form>
    </div>
  );
}

export function EntityTools({ entityId }: { entityId: string }) {
  const scope = useScope();
  const client = useQueryClient();
  const [saved, setSaved] = useState<string | null>(null);
  const profile = useQuery({
    queryKey: ["profile", entityId, scope],
    queryFn: () => get<EntityProfile>(`entities/${entityId}/profile`, scopeQuery(scope)),
  });
  const done = (message: string) => (result: EntityChange) => {
    setSaved(result.operation_id ? message : "Nothing changed.");
    void client.invalidateQueries();
  };
  const rename = useMutation({
    mutationFn: ({ name, type }: { name: string; type: string }) => {
      const body: Record<string, unknown> = { scope: scopeBody(scope), name };
      if (type) body.type = type;
      return patch<EntityChange>(`entities/${entityId}`, body);
    },
    onSuccess: done("Saved."),
  });
  const addAlias = useMutation({
    mutationFn: (alias: string) => post<EntityChange>(`entities/${entityId}/aliases`, { scope: scopeBody(scope), alias }),
    onSuccess: done("Name added."),
  });
  const removeAlias = useMutation({
    mutationFn: (alias: string) => remove<EntityChange>(`entities/${entityId}/aliases/${encodeURIComponent(alias)}`, scopeQuery(scope)),
    onSuccess: done("Name removed."),
  });
  const pending = rename.isPending || addAlias.isPending || removeAlias.isPending;
  const error = rename.error ?? addAlias.error ?? removeAlias.error ?? profile.error;
  const entity = profile.data?.entity;
  return (
    <section className="mt-3 bg-white" aria-label="Entity details">
      <SectionTitle aside="Edits are logged as operations">Name and type</SectionTitle>
      {saved ? <Notice tone="ok">{saved}</Notice> : null}
      {error ? <ErrorNote error={error} /> : null}
      {entity ? (
        <>
          <RenameForm
            key={`${entity.name}|${entity.type ?? ""}`}
            entity={entity}
            pending={pending}
            onSave={(name, type) => rename.mutate({ name, type })}
          />
          <SectionTitle>Also called</SectionTitle>
          <AliasList
            entity={entity}
            pending={pending}
            onAdd={(alias) => addAlias.mutate(alias)}
            onRemove={(alias) => removeAlias.mutate(alias)}
          />
        </>
      ) : null}
      {profile.data && profile.data.mentioned_in.length ? (
        <>
          <SectionTitle aside={profile.data.more ? "showing the first part" : undefined}>Mentioned in</SectionTitle>
          <ul>
            {profile.data.mentioned_in.map((fact) => (
              <FactRow key={fact.id} fact={fact} />
            ))}
          </ul>
        </>
      ) : null}
    </section>
  );
}
