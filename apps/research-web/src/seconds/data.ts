import { useEffect, useMemo, useState } from "react";
import { TradingAxis, type View } from "@lib/research-charts";
import { api } from "@/api";
import { restoreTimelineView } from "@/seconds/overlays";

export type Pins = Record<string, string>;
export type Feature = {
  description: string;
  readiness: string;
  unit: string;
  discrete?: boolean;
};
export type Session = {
  day: string;
  symbol: string | null;
  previous: string | null;
  pending: string | null;
  status: string;
  segments: [number, number][];
};
export type Timeline = {
  pins: Pins;
  features: Record<string, Feature>;
  sessions: Session[];
};
export type SessionWarmup = {
  available: number;
  required: number;
  history_from: string | null;
  earliest: string | null;
};
export type CalendarEvent = [number, string, string, string];
export type EventsResponse = {
  edition: string;
  events: CalendarEvent[];
  omitted: Record<string, number>;
};
export type Stretch = {
  day: string;
  symbol: string | null;
  start: number;
  end: number;
  start_utc: string;
  end_utc: string;
  length_seconds: number;
  explorer_url: string;
};
export type FindResponse = {
  product: string;
  condition: string;
  total_stretches: number | null;
  matched_seconds: number | null;
  defined_seconds: number | null;
  matched_dates: number | null;
  next: Stretch | null;
  prev: Stretch | null;
  stretches: Stretch[];
};
export type ExactPoint = {
  t: number;
  t_utc: string;
  requested_t: number;
  snapped: boolean;
  day: string;
  symbol: string | null;
  status: string;
  reason: string | null;
  covered: boolean;
  printed: boolean;
  eligible: boolean;
  base_eligible: boolean;
  raw_ohlcv: {
    open: number;
    high: number;
    low: number;
    close: number;
    volume: number;
  } | null;
  candle_ohlc: number[] | null;
  values: Record<string, number | null>;
  unavailable: Record<
    string,
    { readiness?: string; session_warmup?: SessionWarmup }
  >;
  session_warmup: Record<string, SessionWarmup>;
  where_defined: boolean | null;
  where_match: boolean | null;
};
export type Polarity = "positive" | "negative" | "note";
export type Annotation = {
  id: string;
  created_at: string;
  product: string;
  tag: string;
  polarity: Polarity;
  note: string;
  start: number;
  end: number;
  at: number;
  at_utc: string;
  day: string;
  symbol: string | null;
  candle: string;
  step: number | null;
  columns: string[];
  where: string | null;
  pivots?: PivotFrame | null;
  pivot_sensitivity?: PivotSensitivity | null;
  derived_pivots?: DerivedPivotSeries | null;
  run?: string | null;
  pins: Pins;
  explorer_url: string;
};
export type InspectResponse = {
  meta: {
    product: string;
    start: number;
    end: number;
    start_utc: string;
    end_utc: string;
    explorer_url: string;
    inspect_command: string;
  };
  markdown: string;
};
export type CandidateCoverage = {
  positive_matched: number;
  positive_defined: number;
  positive_missing: number;
  positive_ineligible: number;
  positive_total: number;
  negative_matched: number;
  negative_defined: number;
  negative_missing: number;
  negative_ineligible: number;
  negative_total: number;
};
export type ComparisonResponse = {
  tag: string;
  counts: { total: number; positive: number; negative: number; note: number };
  pin_mismatches?: number;
  candidate_condition: string | null;
  candidate_coverage: CandidateCoverage | null;
  markdown: string;
};
export type PivotFrame = 0 | 1 | 15 | 60;
export type PivotSensitivity = 0.25 | 0.35 | 0.5 | 0.75 | 1;
export type DerivedPivotSeries = "" | "rsi_60" | "mom_60";
export type PivotRecord = {
  side: "high" | "low";
  day: string;
  symbol: string | null;
  extreme_t: number;
  confirmed_t: number;
  level: number | null;
  threshold: number | null;
  classification: number | null;
};
export type ProvisionalPivot = {
  side: "high" | "low";
  day?: string;
  symbol?: string | null;
  extreme_t: number;
  asof_t?: number;
  level: number | null;
  threshold: number | null;
  progress: number;
  current_value: number | null;
  reversal_remaining: number | null;
};
export type PivotTrendSeries = {
  t: number[];
  v: (number | null)[];
};
export type PivotsResponse = {
  product: string;
  frame: number;
  series: "price" | "rsi" | "rsi_60" | "mom_60";
  start: number;
  end: number;
  available: boolean;
  total: number;
  truncated: boolean;
  pivots: PivotRecord[];
  pins: Pins;
  sensitivity?: number;
  source?: "sidecar" | "computed";
  provisional?: ProvisionalPivot | null;
  trend?: PivotTrendSeries | null;
};
export type ReplayRunSummary = {
  id: string;
  version?: string;
  product: string;
  condition: string;
  start: string;
  end: string;
  horizon_seconds: number;
  side: number;
  trades: number;
  total_trades?: number;
  net_ticks: number | null;
  gross_ticks: number | null;
  win_rate: number | null;
  exit_reasons: Record<string, number> | null;
  stop_vol: number | null;
  target_vol: number | null;
  pins: Pins;
};
export type ReplayRunsResponse = {
  product: string;
  runs: ReplayRunSummary[];
};
export type ReplayTrade = {
  decision_t: number;
  entry_t: number;
  exit_t: number;
  side: number;
  entry_price: number | null;
  exit_price: number | null;
  stop_price: number | null;
  target_price: number | null;
  net_ticks: number | null;
  gross_ticks: number | null;
  exit_reason: string | null;
  ambiguous: boolean;
  breakeven_armed?: boolean;
  crossed_unknown: boolean;
  symbol: string | null;
  day: string;
};
export type ReplayTradesResponse = {
  run_id: string;
  version?: string;
  product: string;
  condition: string;
  run_start?: string;
  run_end?: string;
  start: number | null;
  end: number | null;
  side: number;
  horizon_seconds: number;
  pins: Pins;
  total_trades: number;
  truncated: boolean;
  trades: ReplayTrade[];
  equity_t: number[];
  equity_net_ticks: number[];
  trade_entry_t: number[];
  trade_exit_t: number[];
  trade_symbols?: (string | null)[];
};

export const PIVOT_SENSITIVITIES: readonly PivotSensitivity[] = [
  0.25, 0.35, 0.5, 0.75, 1,
];

export function parsePivotFrame(raw: string | null): PivotFrame {
  if (raw === "1") return 1;
  if (raw === "15") return 15;
  if (raw === "60") return 60;
  return 0;
}

export function parsePivotSensitivity(raw: string | null): PivotSensitivity {
  if (!raw) return 1;
  const n = Number(raw);
  return PIVOT_SENSITIVITIES.find((s) => Math.abs(s - n) < 1e-9) ?? 1;
}

export function parseDerivedPivotSeries(
  raw: string | null,
): DerivedPivotSeries {
  if (raw === "rsi_60" || raw === "mom_60") return raw;
  return "";
}

export function parseExplorerHash(urlOrHash: string): URLSearchParams {
  const hashIdx = urlOrHash.indexOf("#");
  const fragment =
    hashIdx >= 0 ? urlOrHash.slice(hashIdx + 1) : urlOrHash.replace(/^#/, "");
  return new URLSearchParams(fragment);
}

export function buildInspectQuery({
  product,
  start,
  end,
  step,
  candle,
  selected,
  pinned,
  where,
  pivots,
  pivotSensitivity,
  derivedPivots,
  run,
  pins,
  note,
  includeSeries,
}: {
  product: string;
  start: number;
  end: number;
  step: number;
  candle: string;
  selected: string[];
  pinned: number | null;
  where: string;
  pivots?: PivotFrame;
  pivotSensitivity?: PivotSensitivity;
  derivedPivots?: DerivedPivotSeries;
  run?: string;
  pins: Pins;
  note?: string;
  includeSeries?: boolean;
}): URLSearchParams {
  const q = new URLSearchParams({
    product,
    start: String(start),
    end: String(end),
    step: String(step),
    candle,
    columns: selected.join(","),
    pins: JSON.stringify(pins),
    origin: location.origin,
  });
  if (pinned !== null) q.set("at", String(pinned));
  if (where) q.set("where", where);
  if (pivots) q.set("pv", String(pivots));
  if ((pivots || derivedPivots) && pivotSensitivity && pivotSensitivity !== 1) {
    q.set("pvs", String(pivotSensitivity));
  }
  if (derivedPivots) q.set("dpv", derivedPivots);
  if (run) q.set("run", run);
  if (note && note.trim()) q.set("note", note.trim());
  if (includeSeries) q.set("series", "1");
  return q;
}

export function newAnnotationId(): string {
  const bytes = new Uint8Array(8);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export function writeApi<T>(
  path: string,
  method: "POST" | "DELETE",
  body?: unknown,
): Promise<T> {
  return api<T>(path, {
    method,
    headers: {
      "X-Research-Client": "research-web",
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
    },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  });
}

export function parseUtcInput(raw: string): number | null {
  const text = raw.trim();
  if (!text) return null;
  if (/^-?\d+$/.test(text)) {
    const n = Number(text);
    return Number.isFinite(n) ? Math.trunc(n) : null;
  }
  let iso = text;
  if (iso.endsWith(" UTC")) iso = iso.slice(0, -4).trim() + "Z";
  if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(iso)) iso = iso.replace(" ", "T");
  if (/^\d{4}-\d{2}-\d{2}$/.test(iso)) iso += "T00:00:00Z";
  else if (!/[zZ]|[+-]\d{2}:?\d{2}$/.test(iso)) iso += "Z";
  const ms = Date.parse(iso);
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : null;
}

export function isDiscreteFeature(name: string, feature?: Feature): boolean {
  if (feature?.discrete !== undefined) return feature.discrete;
  if (feature?.unit === "flag") return true;
  return (
    /^(price_high_class|price_low_class|rsi_high_class|rsi_low_class|price_trend|rsi_trend|high_agreement|low_agreement|consolidating|opposing_breach|trend_invalidated|close_above_high|close_below_low|volume_confirmed_direction)_/.test(
      name,
    ) || name.endsWith(".approximate")
  );
}

export function warmupDetail(progress: SessionWarmup | undefined) {
  if (!progress) return "";
  const count = `${progress.available} of ${progress.required} prior sessions`;
  const earliest =
    progress.available < progress.required && progress.earliest
      ? ` · sufficient history possible ${progress.earliest} with continuous coverage`
      : "";
  return ` · ${count}${earliest}`;
}
export function useData<T>(url: string | null) {
  const [result, setResult] = useState<{
    url: string;
    data?: T;
    error?: string;
  }>();
  useEffect(() => {
    if (!url) return;
    const controller = new AbortController();
    api<T>(url, { signal: controller.signal })
      .then((data) => setResult({ url, data }))
      .catch((e) => {
        if (!controller.signal.aborted) setResult({ url, error: String(e) });
      });
    return () => controller.abort();
  }, [url]);
  return result?.url === url ? result : undefined;
}
export function useTimelineView(
  sessions: Session[],
  initialHash?: URLSearchParams,
  minSpan = 10,
) {
  const [hash] = useState(
    () => initialHash ?? parseExplorerHash(location.hash),
  );
  const axis = useMemo(
    () =>
      new TradingAxis(
        sessions.flatMap((s) =>
          s.segments.map(([start, end]) => ({ start, end, label: s.day })),
        ),
      ),
    [sessions],
  );
  const initial = useMemo(() => {
    const t = Number(hash.get("a")),
      end = Number(hash.get("b"));
    if (
      t &&
      end > t &&
      end > axis.spans[0].start &&
      t < axis.spans[axis.spans.length - 1].end
    )
      return restoreTimelineView(axis, t, end, minSpan);
    const session =
      [...sessions].reverse().find((s) => s.status === "active") ??
      sessions[sessions.length - 1];
    const firstOpen = axis.toU(session.segments[0][0]);
    const lastClose = axis.toU(
      session.segments[session.segments.length - 1][1],
    );
    return {
      u0: Math.max(firstOpen, lastClose - 7200),
      u1: Math.min(axis.total, lastClose),
    };
  }, [sessions, axis, hash, minSpan]);
  return { axis, hash, initial };
}

export function sessionOpenView(axis: TradingAxis, session: Session): View {
  const [start, end] = session.segments[0];
  const u0 = axis.toU(start);
  return { u0, u1: Math.min(axis.total, u0 + Math.min(3600, end - start)) };
}

export function viewBounds(axis: TradingAxis, view: View) {
  return {
    start: Math.floor(axis.toT(view.u0)),
    end: Math.ceil(axis.toT(Math.max(view.u0, view.u1 - 1)) + 1),
  };
}

export function useLocation({
  opportunityRun,
  everyStart,
  product,
  start,
  end,
  selected,
  candle,
  step,
  pinned,
  where,
  pivots,
  pivotSensitivity,
  derivedPivots,
  run,
  pins,
}: {
  product: string;
  start: number;
  end: number;
  selected?: string[];
  candle?: string;
  step?: number;
  pinned?: number | null;
  where?: string;
  pivots?: PivotFrame;
  pivotSensitivity?: PivotSensitivity;
  derivedPivots?: DerivedPivotSeries;
  run?: string;
  opportunityRun?: string;
  everyStart?: boolean;
  pins: Pins;
}) {
  const next = new URLSearchParams({
    p: product,
    a: String(start),
    b: String(end),
    pins: JSON.stringify(pins),
  });
  if (selected) next.set("c", selected.join(","));
  if (candle) next.set("candle", candle);
  if (step && step > 0) next.set("s", String(step));
  if (pinned !== undefined && pinned !== null) next.set("at", String(pinned));
  if (where) next.set("w", where);
  if (pivots) next.set("pv", String(pivots));
  if ((pivots || derivedPivots) && pivotSensitivity && pivotSensitivity !== 1) {
    next.set("pvs", String(pivotSensitivity));
  }
  if (derivedPivots) next.set("dpv", derivedPivots);
  if (run) next.set("run", run);
  if (opportunityRun) {
    next.set("opps", opportunityRun);
    if (everyStart) next.set("every", "1");
  }
  const hash = "#" + next;
  useEffect(() => {
    history.replaceState(null, "", hash);
  }, [hash]);
}
