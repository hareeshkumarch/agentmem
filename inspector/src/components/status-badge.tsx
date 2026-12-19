import { STATUS_STYLES } from "@/lib/format";
import type { DisplayStatus } from "@/lib/types";

export function StatusBadge({ status }: { status: DisplayStatus | "erased" }) {
  return (
    <span className={`inline-flex items-center rounded border px-1.5 py-0.5 text-[11px] font-medium ${STATUS_STYLES[status]}`}>
      {status}
    </span>
  );
}
