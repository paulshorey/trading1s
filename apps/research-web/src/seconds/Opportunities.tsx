import type { Cursor, VLine } from "@lib/research-charts";
import { timeFormatter } from "@/signals/format";

const format = timeFormatter("UTC");
const colors = { held: "#42db91", crossed: "#ff696e" };

export type Opportunity = {
  t: number;
  held: boolean;
  side: 1 | -1;
  reach: number;
  target: number;
  adverse: number;
  peak: number;
  retained: number;
  change: number;
};

type Run = {
  id: string;
  first: string;
  last: string;
  spec: {
    horizon: number;
    reach: number;
    target_vol: number;
    min_ticks: number;
    adverse: number;
    retain: number;
  };
};
export type OpportunityResponse = {
  run?: string;
  runs: Run[];
  markers: Opportunity[];
  zoom?: boolean;
};

export function opportunityLines(markers: Opportunity[]): VLine[] {
  return markers.map((m) => ({
    t: m.t,
    color: m.held ? colors.held : colors.crossed,
    label: (m.side === 1 ? "↑ " : "↓ ") + (m.held ? "Held" : "Through start"),
    priority: 5,
    data: { opportunity: m.t },
  }));
}

export function opportunityHit(c: Cursor | null) {
  if (!c) return null;
  let best: number | null = null;
  let distance = Infinity;
  for (const hit of c.hits) {
    const t = (hit.data as { opportunity?: number } | null)?.opportunity;
    const dx = Math.abs(hit.x - c.x);
    if (t !== undefined && dx < distance) {
      best = t;
      distance = dx;
    }
  }
  return best;
}

export function OpportunityBar({
  result,
  every,
  onEvery,
  onRun,
  active,
  onPin,
}: {
  result?: { data?: OpportunityResponse; error?: string };
  every: boolean;
  onEvery: (every: boolean) => void;
  onRun: (id: string) => void;
  active: number | null;
  onPin: (t: number) => void;
}) {
  const data = result?.data;
  const run = data?.runs.find((r) => r.id === data.run);
  const markers = data?.markers ?? [];
  const held = markers.filter((m) => m.held).length;
  const index = markers.findIndex((m) => m.t === active);
  const current = markers[index];
  const spec = run?.spec;
  const hint =
    result?.error ??
    (!data
      ? "Loading opportunities…"
      : !run
        ? "No opportunity scan for this dataset revision"
        : data.zoom
          ? "Zoom in to see opportunities"
          : !markers.length
            ? "No examples in view"
            : "");
  return (
    <div
      className="opportunity-bar"
      aria-label="Historical opportunity review"
      role="region"
    >
      <strong>Hindsight</strong>
      <select
        aria-label="Opportunity spacing"
        value={every ? "all" : "review"}
        onChange={(e) => onEvery(e.target.value === "all")}
      >
        <option value="review">Review examples</option>
        <option value="all">Every start</option>
      </select>
      {data && data.runs.length > 1 && (
        <select
          aria-label="Opportunity scan"
          value={data.run}
          onChange={(e) => onRun(e.target.value)}
        >
          {data.runs.map((r) => (
            <option key={r.id} value={r.id}>
              {r.first} – {r.last} · {r.id.slice(0, 8)}
            </option>
          ))}
        </select>
      )}
      {spec && (
        <span
          title={`Scan ${run.id} · ${run.first} – ${run.last}. Initial adverse movement ≤ ${spec.adverse * 100}% of target. After reaching the target, red requires a later low below the start for an up move or a later high above it for a down move.`}
        >
          ≥{spec.min_ticks} ticks · {spec.target_vol}× vol in {spec.reach}s ·
          retain {spec.retain * 100}% through {spec.horizon}s
        </span>
      )}
      {hint ? (
        <span role="status">{hint}</span>
      ) : (
        <>
          <span style={{ color: colors.held }}>│ {held} held</span>
          <span style={{ color: colors.crossed }}>
            │ {markers.length - held} crossed start
          </span>
          <div className="opportunity-step">
            <button
              type="button"
              aria-label="Previous visible opportunity"
              disabled={index === 0}
              onClick={() =>
                onPin(markers[index < 0 ? markers.length - 1 : index - 1].t)
              }
            >
              ◀
            </button>
            <button
              type="button"
              aria-label="Next visible opportunity"
              disabled={index === markers.length - 1}
              onClick={() => onPin(markers[index + 1].t)}
            >
              ▶
            </button>
          </div>
          {current ? (
            <span className="opportunity-detail">
              {format(current.t, "full")} · {current.side === 1 ? "Up" : "Down"}{" "}
              · {current.held ? "Held" : "Crossed the starting price"} ·{" "}
              {current.target} ticks in {current.reach}s · adverse{" "}
              {current.adverse} · peak {current.peak} · retained{" "}
              {(100 * current.retained).toFixed(1)}% · final{" "}
              {current.change > 0 ? "+" : ""}
              {current.change} ticks
            </span>
          ) : (
            <span className="opportunity-detail">
              Hover a line to inspect the move or click to pin its start.
            </span>
          )}
        </>
      )}
    </div>
  );
}
