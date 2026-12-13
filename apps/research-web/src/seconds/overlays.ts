import type { Box, Layer, Marker, Pane, Segment } from "@lib/research-charts";
import type {
  PivotRecord,
  ReplayRunSummary,
  ReplayTrade,
  ReplayTradesResponse,
} from "@/seconds/data";

const PIVOT_COLOR = "#c9a0ff";
const PIVOT_LABEL_CAP = 120;
const TRADE_BOX_CAP = 150;
const UP_COLOR = "#70ceb1";
const DOWN_COLOR = "#f28972";
const WARN_COLOR = "#ffbd65";
const ENTRY_COLOR = "#e8eef1";

export function pivotClassText(pivot: PivotRecord): string | undefined {
  const cls = pivot.classification;
  if (cls === null || cls === undefined) return undefined;
  const isHigh = pivot.side === "high";
  if (cls === 0) return isHigh ? "EH" : "EL";
  return (cls > 0 ? "H" : "L") + (isHigh ? "H" : "L");
}

/** Build causal pivot overlay layers: extreme triangles, dotted confirmation leads, and hollow confirmation circles. */
export function pivotOverlayLayers(
  pivots: PivotRecord[],
  maxConfirmedT: number,
): Layer[] {
  const valid = pivots.filter(
    (p): p is PivotRecord & { level: number } =>
      p.level !== null &&
      Number.isFinite(p.level) &&
      p.confirmed_t <= maxConfirmedT,
  );
  if (!valid.length) return [];
  const labelled = valid.length <= PIVOT_LABEL_CAP;
  const leads: Segment[] = [];
  const confirmations: Marker[] = [];
  const extremes: Marker[] = [];
  for (const p of valid) {
    leads.push({
      t0: p.extreme_t,
      y0: p.level,
      t1: p.confirmed_t,
      y1: p.level,
      color: PIVOT_COLOR + "99",
      dash: [2, 2],
    });
    confirmations.push({
      t: p.confirmed_t,
      y: p.level,
      shape: "circle",
      size: 2.5,
      color: PIVOT_COLOR,
      hollow: true,
    });
    extremes.push({
      t: p.extreme_t,
      y: p.level,
      shape: p.side === "high" ? "down" : "up",
      color: PIVOT_COLOR,
      size: 4.5,
      text: labelled ? pivotClassText(p) : undefined,
    });
  }
  return [
    { type: "segments", items: leads },
    { type: "markers", items: confirmations },
    { type: "markers", items: extremes },
  ];
}

/** Build replay trade overlay layers on Price: bracket boxes, dotted paths, entry triangles, and exit crosses. */
export function replayTradeLayers(trades: ReplayTrade[]): Layer[] {
  const valid = trades.filter(
    (tr): tr is ReplayTrade & { entry_price: number; exit_price: number } =>
      tr.entry_price !== null &&
      tr.exit_price !== null &&
      Number.isFinite(tr.entry_price) &&
      Number.isFinite(tr.exit_price),
  );
  if (!valid.length) return [];
  const showBoxes = valid.length <= TRADE_BOX_CAP;
  const boxes: Box[] = [];
  const paths: Segment[] = [];
  const marks: Marker[] = [];
  for (const tr of valid) {
    const won = (tr.net_ticks ?? 0) > 0;
    const outcomeColor = tr.crossed_unknown
      ? WARN_COLOR
      : won
        ? UP_COLOR
        : DOWN_COLOR;
    if (showBoxes) {
      if (tr.target_price !== null && Number.isFinite(tr.target_price)) {
        boxes.push({
          t0: tr.entry_t,
          t1: tr.exit_t,
          y0: tr.entry_price,
          y1: tr.target_price,
          color: UP_COLOR + "24",
          stroke: UP_COLOR + "55",
        });
      }
      if (tr.stop_price !== null && Number.isFinite(tr.stop_price)) {
        boxes.push({
          t0: tr.entry_t,
          t1: tr.exit_t,
          y0: tr.entry_price,
          y1: tr.stop_price,
          color: DOWN_COLOR + "24",
          stroke: DOWN_COLOR + "55",
        });
      }
    }
    paths.push({
      t0: tr.entry_t,
      y0: tr.entry_price,
      t1: tr.exit_t,
      y1: tr.exit_price,
      color: outcomeColor,
      width: showBoxes ? 1.6 : 1.1,
      dash: [3, 3],
    });
    marks.push(
      {
        t: tr.entry_t,
        y: tr.entry_price,
        shape: tr.side > 0 ? "up" : "down",
        color: ENTRY_COLOR,
        size: showBoxes ? 5.5 : 3.5,
      },
      {
        t: tr.exit_t,
        y: tr.exit_price,
        shape: "cross",
        color: outcomeColor,
        size: showBoxes ? 4.5 : 3,
      },
    );
  }
  const layers: Layer[] = [];
  if (boxes.length) layers.push({ type: "boxes", items: boxes });
  if (paths.length) layers.push({ type: "segments", items: paths });
  if (marks.length) layers.push({ type: "markers", items: marks });
  return layers;
}

function upperBound(values: ArrayLike<number>, target: number): number {
  let lo = 0;
  let hi = values.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (values[mid] <= target) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

/** Build a compact stepped Replay Equity (net ticks) pane for an active replay run. */
export function replayEquityPane(data: ReplayTradesResponse): Pane | null {
  if (!data.equity_t.length) return null;
  const eqT: number[] = [];
  const eqY: number[] = [];
  let prev = 0;
  for (let i = 0; i < data.equity_t.length; i++) {
    const next = data.equity_net_ticks[i] ?? prev;
    eqT.push(data.equity_t[i], data.equity_t[i]);
    eqY.push(prev, next);
    prev = next;
  }
  const finalColor = prev >= 0 ? UP_COLOR : DOWN_COLOR;
  return {
    id: "replay:equity",
    title: "Replay Equity (net ticks)",
    height: 110,
    format: (v) => (v > 0 ? `+${v.toFixed(1)}` : v.toFixed(1)),
    layers: [
      { type: "hlines", items: [{ y: 0, color: "#768a9444", dash: [3, 3] }] },
      { type: "line", t: eqT, y: eqY, color: finalColor, width: 1.5 },
    ],
    legend: (_index, cursorT) => {
      if (cursorT === null || cursorT === undefined) {
        return [
          { label: "trades", value: String(data.equity_t.length) },
          {
            label: "net",
            value: `${prev >= 0 ? "+" : ""}${prev.toFixed(1)}t`,
            color: finalColor,
          },
        ];
      }
      const k = upperBound(data.equity_t, cursorT) - 1;
      const cum = k < 0 ? 0 : (data.equity_net_ticks[k] ?? 0);
      return [
        { label: "closed", value: String(k + 1) },
        {
          label: "cumulative",
          value: `${cum >= 0 ? "+" : ""}${cum.toFixed(1)}t`,
          color: cum >= 0 ? UP_COLOR : DOWN_COLOR,
        },
      ];
    },
  };
}

export function formatRunOption(run: ReplayRunSummary): string {
  const net =
    run.net_ticks !== null
      ? `${run.net_ticks >= 0 ? "+" : ""}${run.net_ticks.toFixed(1)}t`
      : "—";
  const cond =
    run.condition.length > 32
      ? run.condition.slice(0, 31) + "…"
      : run.condition;
  return `${run.id.slice(0, 8)} · ${run.trades}t · ${net} · ${cond}`;
}
