"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import { Button, Field, inputClass } from "@/components/ui";
import { safeNextPath } from "@/lib/paths";

export function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <div className="mx-auto mt-24 max-w-sm bg-white p-6 shadow-sm">
      <h1 className="text-base font-semibold text-slate-900">Sign in to the inspector</h1>
      <form
        className="mt-4 flex flex-col gap-3"
        onSubmit={async (event) => {
          event.preventDefault();
          setBusy(true);
          setError(null);
          try {
            const response = await fetch("/api/session", {
              method: "POST",
              headers: { "content-type": "application/json" },
              body: JSON.stringify({ password }),
            });
            if (response.ok) {
              router.replace(safeNextPath(params.get("next")));
              router.refresh();
              return;
            }
            const payload = (await response.json().catch(() => null)) as { error?: { message?: string } } | null;
            setError(payload?.error?.message ?? `Sign-in failed (${response.status}).`);
          } catch {
            setError("The inspector could not be reached.");
          } finally {
            setBusy(false);
          }
        }}
      >
        <Field label="Password">
          <input
            aria-label="Password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            className={inputClass}
          />
        </Field>
        {error ? (
          <p role="alert" className="text-sm text-red-700">
            {error}
          </p>
        ) : null}
        <Button type="submit" tone="primary" disabled={busy || password.length === 0}>
          Sign in
        </Button>
      </form>
    </div>
  );
}
