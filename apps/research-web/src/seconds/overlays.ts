import type {
  Box,
  Layer,
  Marker,
  Pane,
  Segment,
  TradingAxis,
  View,
} from "@lib/research-charts";
import type {
  Pins,
  PivotRecord,
  PivotTrendSeries,
  ProvisionalPivot,
  ReplayRunSummary,
  ReplayTrade,
  ReplayTradesResponse,
  Session,
} from "@/seconds/data";

const PIVOT_COLOR = "#c9a0ff";
const PIVOT_LABEL_CAP = 120;
const TRADE_BOX_CAP = 150;
const UP_COLOR = "#70ceb1";
const DOWN_COLOR = "#f28972";
const WARN_COLOR = "#ffbd65";
const ENTRY_COLOR = "#e8eef1";

export type SymbolSpan = {
  start: number;
  end: number;
  symbol: string | null;
};

/**
 * Restore an explicit `[start, end]` URL range into chart axis coordinates without
 * allowing `TimeChartEngine.clamp()`'s minimum span to advance the right edge `u1`
 * past the saved causal cutoff. Any missing width is reconstructed on the left using
 * the negative-coordinate padding `TimeChartEngine` allows on programmatic `setView()`.
 */
export function restoreTimelineView(
  axis: Pick<TradingAxis, "total" | "toU">,
  start: number,
  end: number,
  minSpan = 10,
): View {
  const u1 = axis.toU(end);
  const rawU0 = axis.toU(start);
  const least = Math.min(Math.max(1, axis.total), minSpan);
  const u0 = u1 - rawU0 < least ? u1 - least : rawU0;
  return { u0, u1 };
}

export function buildSymbolSpans(
  sessions: readonly Pick<Session, "symbol" | "segments">[],
): SymbolSpan[] {
  const spans: SymbolSpan[] = [];
  for (const s of sessions) {
    for (const [start, end] of s.segments) {
      spans.push({ start, end, symbol: s.symbol });
    }
  }
  spans.sort((a, b) => a.start - b.start || a.end - b.end);
  return spans;
}

/** True iff `symbol` is the displayed contract at timestamp `t` in `spans`. */
export function symbolMatchesAt(
  spans: readonly SymbolSpan[],
  t: number,
  symbol: string | null | undefined,
): boolean {
  if (!symbol || !spans.length) return false;
  let lo = 0;
  let hi = spans.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (spans[mid].start <= t) lo = mid + 1;
    else hi = mid;
  }
  for (let i = lo - 1; i >= 0 && i >= lo - 2; i--) {
    const sp = spans[i];
    if (t >= sp.start && t <= sp.end && sp.symbol === symbol) return true;
    if (sp.end < t) break;
  }
  return false;
}

/** Count pivots (sorted ascending by `confirmed_t`) confirmed at or before `edgeT`. */
export function countConfirmedAt(
  pivots: readonly Pick<PivotRecord, "confirmed_t">[],
  edgeT: number,
): number {
  const cutoff = Math.floor(edgeT);
  let lo = 0;
  let hi = pivots.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (pivots[mid].confirmed_t <= cutoff) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

/** True iff a replay run matches the currently displayed product and every pinned dataset it used. */
export function isReplayCompatible(
  run: { product: string; pins: Pins },
  product: string,
  timelinePins: Pins,
): boolean {
  if (run.product !== product) return false;
  const entries = Object.entries(run.pins);
  if (!entries.length) return false;
  return entries.every(([k, v]) => timelinePins[k] === v);
}

export function pivotClassText(pivot: PivotRecord): string | undefined {
  const cls = pivot.classification;
  if (cls === null || cls === undefined) return undefined;
  const isHigh = pivot.side === "high";
  if (cls === 0) return isHigh ? "EH" : "EL";
  return (cls > 0 ? "H" : "L") + (isHigh ? "H" : "L");
}

/** Build causal pivot overlay layers: extreme triangles, dotted confirmation leads, hollow confirmation circles, and optional developing provisional diamond. */
export function pivotOverlayLayers(
  pivots: PivotRecord[],
  maxConfirmedT: number,
  symbolSpans: readonly SymbolSpan[],
  provisional?: ProvisionalPivot | null,
): Layer[] {
  const cutoff = Math.floor(maxConfirmedT);
  const valid = pivots.filter(
    (p): p is PivotRecord & { level: number } =>
      p.level !== null && Number.isFinite(p.level) && p.confirmed_t <= cutoff,
  );
  const labelled = valid.length <= PIVOT_LABEL_CAP;
  const leads: Segment[] = [];
  const confirmations: Marker[] = [];
  const extremes: Marker[] = [];
  for (const p of valid) {
    const extremeOk = symbolMatchesAt(symbolSpans, p.extreme_t, p.symbol);
    const confirmedOk = symbolMatchesAt(symbolSpans, p.confirmed_t, p.symbol);
    if (!extremeOk && !confirmedOk) continue;
    const label = labelled ? pivotClassText(p) : undefined;
    if (extremeOk && confirmedOk) {
      leads.push({
        t0: p.extreme_t,
        y0: p.level,
        t1: p.confirmed_t,
        y1: p.level,
        color: PIVOT_COLOR + "99",
        dash: [2, 2],
        knownAt: p.confirmed_t,
      });
    }
    if (confirmedOk) {
      confirmations.push({
        t: p.confirmed_t,
        y: p.level,
        shape: "circle",
        size: extremeOk ? 2.5 : 3.5,
        color: PIVOT_COLOR,
        hollow: true,
        text: extremeOk ? undefined : label,
        knownAt: p.confirmed_t,
      });
    }
    if (extremeOk) {
      extremes.push({
        t: p.extreme_t,
        y: p.level,
        shape: p.side === "high" ? "down" : "up",
        color: PIVOT_COLOR,
        size: 4.5,
        text: label,
        knownAt: p.confirmed_t,
      });
    }
  }
  const provSegments: Segment[] = [];
  const provMarkers: Marker[] = [];
  const provAsofT =
    provisional?.asof_t !== undefined && Number.isFinite(provisional.asof_t)
      ? Math.floor(provisional.asof_t)
      : null;
  if (
    provisional &&
    provisional.level !== null &&
    Number.isFinite(provisional.level) &&
    provisional.extreme_t <= cutoff &&
    provAsofT !== null &&
    provAsofT <= cutoff &&
    (!provisional.symbol ||
      symbolMatchesAt(symbolSpans, provisional.extreme_t, provisional.symbol))
  ) {
    const asofT = provAsofT;
    const knownAt = Math.max(provisional.extreme_t, asofT);
    const pct = Math.round(
      Math.max(0, Math.min(1, provisional.progress)) * 100,
    );
    const text = `${provisional.side === "high" ? "~H" : "~L"} ${pct}%`;
    if (
      asofT > provisional.extreme_t &&
      (!provisional.symbol ||
        symbolMatchesAt(symbolSpans, asofT, provisional.symbol))
    ) {
      provSegments.push({
        t0: provisional.extreme_t,
        y0: provisional.level,
        t1: asofT,
        y1: provisional.level,
        color: WARN_COLOR + "aa",
        dash: [3, 3],
        width: 1.2,
        knownAt,
      });
    }
    provMarkers.push({
      t: provisional.extreme_t,
      y: provisional.level,
      shape: "diamond",
      hollow: true,
      color: WARN_COLOR,
      size: 5.5,
      text,
      knownAt,
    });
  }
  const layers: Layer[] = [];
  if (leads.length) layers.push({ type: "segments", items: leads });
  if (provSegments.length)
    layers.push({ type: "segments", items: provSegments });
  if (confirmations.length)
    layers.push({ type: "markers", items: confirmations, scale: true });
  if (extremes.length)
    layers.push({ type: "markers", items: extremes, scale: true });
  if (provMarkers.length)
    layers.push({ type: "markers", items: provMarkers, scale: true });
  return layers;
}

/** Causal as-of lookup of a downsampled pivot trend value at timestamp `t` (bounded by `maxT`). */
export function trendValueAt(
  trend: PivotTrendSeries | null | undefined,
  t: number,
  maxT: number,
): number | null {
  if (!trend || !trend.t.length || t > maxT) return null;
  const k = upperBound(trend.t, t) - 1;
  if (k < 0) return null;
  return trend.v[k] ?? null;
}

/** Build replay trade overlay layers on Price: bracket boxes, dotted paths, entry triangles, and exit crosses. */
export function replayTradeLayers(
  trades: ReplayTrade[],
  symbolSpans: readonly SymbolSpan[],
): Layer[] {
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
    const entryOk = symbolMatchesAt(symbolSpans, tr.entry_t, tr.symbol);
    const exitOk = symbolMatchesAt(symbolSpans, tr.exit_t, tr.symbol);
    if (!entryOk && !exitOk) continue;
    const won = (tr.net_ticks ?? 0) > 0;
    const outcomeColor = tr.crossed_unknown
      ? WARN_COLOR
      : won
        ? UP_COLOR
        : DOWN_COLOR;
    if (entryOk && exitOk) {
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
    }
    if (entryOk) {
      marks.push({
        t: tr.entry_t,
        y: tr.entry_price,
        shape: tr.side > 0 ? "up" : "down",
        color: ENTRY_COLOR,
        size: showBoxes ? 5.5 : 3.5,
        text: !exitOk && tr.symbol ? `${tr.symbol}→` : undefined,
      });
    }
    if (exitOk) {
      marks.push({
        t: tr.exit_t,
        y: tr.exit_price,
        shape: "cross",
        color: outcomeColor,
        size: showBoxes ? 4.5 : 3,
        text:
          showBoxes && tr.breakeven_armed && tr.exit_reason === "stop"
            ? "BE"
            : undefined,
      });
    }
  }
  const layers: Layer[] = [];
  if (boxes.length) layers.push({ type: "boxes", items: boxes });
  if (paths.length) layers.push({ type: "segments", items: paths });
  if (marks.length) layers.push({ type: "markers", items: marks, scale: true });
  return layers;
}

/** Resolve UTC second bounds covering a replay run's declared clearing dates `[runStart, runEnd]`. */
export function replayRunBounds(
  sessions: readonly Pick<Session, "day" | "segments">[],
  runStart?: string,
  runEnd?: string,
): { start: number; end: number } | undefined {
  if (!runStart || !runEnd) return undefined;
  let start = Infinity;
  let end = -Infinity;
  for (const s of sessions) {
    if (s.day < runStart || s.day > runEnd) continue;
    for (const [segStart, segEnd] of s.segments) {
      if (segStart < start) start = segStart;
      if (segEnd > end) end = segEnd;
    }
  }
  return start <= end ? { start, end } : undefined;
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
export function replayEquityPane(
  data: ReplayTradesResponse,
  bounds?: { start: number; end: number },
): Pane | null {
  if (!data.equity_t.length) return null;
  const eqT: number[] = [];
  const eqY: number[] = [];
  if (bounds && bounds.start < data.equity_t[0]) {
    eqT.push(bounds.start);
    eqY.push(0);
  }
  let prev = 0;
  for (let i = 0; i < data.equity_t.length; i++) {
    const next = data.equity_net_ticks[i] ?? prev;
    eqT.push(data.equity_t[i], data.equity_t[i]);
    eqY.push(prev, next);
    prev = next;
  }
  if (bounds && bounds.end > data.equity_t[data.equity_t.length - 1]) {
    eqT.push(bounds.end);
    eqY.push(prev);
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
          { label: "verified", value: String(data.equity_t.length) },
          {
            label: "net",
            value: `${prev >= 0 ? "+" : ""}${prev.toFixed(1)}t`,
            color: finalColor,
          },
        ];
      }
      if (bounds && (cursorT < bounds.start || cursorT > bounds.end)) {
        return [{ label: "replay", value: "outside run dates" }];
      }
      const k = upperBound(data.equity_t, cursorT) - 1;
      const cum = k < 0 ? 0 : (data.equity_net_ticks[k] ?? 0);
      return [
        { label: "verified", value: String(k + 1) },
        {
          label: "cumulative",
          value: `${cum >= 0 ? "+" : ""}${cum.toFixed(1)}t`,
          color: cum >= 0 ? UP_COLOR : DOWN_COLOR,
        },
      ];
    },
  };
}

export function formatRunOption(
  run: ReplayRunSummary,
  compatible = true,
): string {
  const net =
    run.net_ticks !== null
      ? `${run.net_ticks >= 0 ? "+" : ""}${run.net_ticks.toFixed(1)}t`
      : "—";
  const cond =
    run.condition.length > 32
      ? run.condition.slice(0, 31) + "…"
      : run.condition;
  const suffix = compatible ? "" : " · other pins";
  return `${run.id.slice(0, 8)} · ${run.trades}t · ${net} · ${cond}${suffix}`;
}
