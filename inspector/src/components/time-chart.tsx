import { STATUS_FILL, formatDate, formatMoment } from "@/lib/format";
import type { Fact } from "@/lib/types";

const WIDTH = 720;
const ROW = 34;
const LEFT = 170;

function bounds(facts: Fact[], now: number): [number, number] {
  const times: number[] = [now];
  for (const fact of facts) {
    for (const value of [fact.valid_from, fact.valid_to, fact.recorded_at, fact.superseded_at]) {
      if (value) times.push(new Date(value).getTime());
    }
  }
  const low = times.reduce((least, value) => Math.min(least, value), now);
  const high = times.reduce((most, value) => Math.max(most, value), now);
  const pad = Math.max((high - low) * 0.04, 60_000);
  return [low - pad, high + pad];
}

export function DualTimeChart({ facts, now }: { facts: Fact[]; now: number }) {
  const [low, high] = bounds(facts, now);
  const x = (value: string | null, fallback: number) =>
    LEFT + ((value ? new Date(value).getTime() : fallback) - low) / (high - low) * (WIDTH - LEFT - 10);
  const height = facts.length * ROW * 2 + 40;
  return (
    <figure className="overflow-x-auto px-4 py-3">
      <svg width={WIDTH} height={height} role="img" aria-label="Valid time and recorded time for each version">
        <text x={LEFT} y={14} fontSize={11} fill="#64748b">
          {formatDate(new Date(low).toISOString())}
        </text>
        <text x={WIDTH - 10} y={14} fontSize={11} fill="#64748b" textAnchor="end">
          {formatDate(new Date(high).toISOString())}
        </text>
        {facts.map((fact, index) => {
          const top = 24 + index * ROW * 2;
          const fill = STATUS_FILL[fact.display_status];
          const validStart = x(fact.valid_from, low);
          const validEnd = x(fact.valid_to, now);
          const recordStart = x(fact.recorded_at, low);
          const recordEnd = x(fact.superseded_at, now);
          return (
            <g key={fact.id} data-testid="version-row">
              <text x={0} y={top + 12} fontSize={12} fill="#0f172a">
                {fact.object.display.slice(0, 22)}
              </text>
              <text x={0} y={top + 26} fontSize={10} fill="#64748b">
                {fact.display_status}
              </text>
              <text x={LEFT - 6} y={top + 12} fontSize={10} fill="#64748b" textAnchor="end">
                true
              </text>
              <rect x={validStart} y={top + 3} width={Math.max(validEnd - validStart, 2)} height={12} rx={2} fill={fill}>
                <title>{`valid ${formatDate(fact.valid_from, "unknown start")} → ${formatDate(fact.valid_to, "now")}`}</title>
              </rect>
              <text x={LEFT - 6} y={top + 30} fontSize={10} fill="#64748b" textAnchor="end">
                believed
              </text>
              <rect
                x={recordStart}
                y={top + 21}
                width={Math.max(recordEnd - recordStart, 2)}
                height={12}
                rx={2}
                fill="none"
                stroke={fill}
                strokeWidth={2}
              >
                <title>{`recorded ${formatMoment(fact.recorded_at)} → ${fact.superseded_at ? formatMoment(fact.superseded_at) : "still believed"}`}</title>
              </rect>
            </g>
          );
        })}
      </svg>
      <figcaption className="text-xs text-slate-500">
        Filled bars show when each value was true in the world. Outlined bars show when the store believed that version.
      </figcaption>
    </figure>
  );
}
