import type { DisplayStatus } from "@/lib/types";

const dateFormat = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const timeFormat = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  timeZone: "UTC",
});

export function formatDate(value: string | null | undefined, open = "open"): string {
  if (!value) return open;
  return dateFormat.format(new Date(value));
}

export function formatMoment(value: string | null | undefined): string {
  if (!value) return "";
  return `${timeFormat.format(new Date(value))} UTC`;
}

export function validRange(from: string | null, to: string | null): string {
  return `${formatDate(from, "unknown start")} → ${formatDate(to, "now")}`;
}

export const STATUS_STYLES: Record<DisplayStatus | "erased", string> = {
  active: "bg-emerald-100 text-emerald-900 border-emerald-300",
  superseded: "bg-slate-100 text-slate-700 border-slate-300",
  expired: "bg-orange-50 text-orange-800 border-orange-200",
  ended: "bg-slate-100 text-slate-700 border-slate-300",
  contested: "bg-amber-100 text-amber-900 border-amber-300",
  retracted: "bg-rose-100 text-rose-900 border-rose-300",
  erased: "bg-white text-slate-500 border-slate-300 border-dashed",
};

export const STATUS_FILL: Record<DisplayStatus | "erased", string> = {
  active: "#10b981",
  superseded: "#94a3b8",
  expired: "#fb923c",
  ended: "#94a3b8",
  contested: "#f59e0b",
  retracted: "#f43f5e",
  erased: "#e2e8f0",
};

export function toIsoAtUtcMidnight(day: string): string | undefined {
  if (!day) return undefined;
  const parsed = new Date(`${day}T23:59:59.999Z`);
  return Number.isNaN(parsed.getTime()) ? undefined : parsed.toISOString();
}
