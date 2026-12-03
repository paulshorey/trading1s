import { api } from "@/api";

export type Column = (number | null)[];

export type Session = {
  day: string;
  /** Scheduled [open, close] pairs in UTC seconds. */
  segments: [number, number][];
  contracts: string[];
  front: string | null;
  reason: string | null;
  structure: boolean;
};

export type Timeline = {
  product: string;
  tick: number;
  frames: { name: string; step: number }[];
  features: [string, string][];
  structure: [string, string][];
  clocks: [string, string][];
  levels: number[];
  bucket_limit: number;
  sessions: Session[];
};

/** Confirmation second, extreme second, side (+1 high), level, class, frozen threshold. */
export type Pivot = [number, number, 1 | -1, number, number, number];
export type PivotSet = { count: number; events: Pivot[] | null };

export type WindowData = {
  start: number;
  end: number;
  step: number;
  symbol: string;
  sessions: { day: string; symbol: string; rows: number }[];
  t: number[];
  quality?: number[];
  o?: Column;
  h?: Column;
  l?: Column;
  c?: Column;
  v?: Column;
  clocks?: Record<string, Column>;
  frames: Record<string, Record<string, Column>>;
  pivots: Record<string, { price: PivotSet; rsi: PivotSet }>;
  structure?: Record<string, Column>;
  /** 1 or 0 where decision structure is published, and null for a session without it. */
  eligible?: Column;
};

export type EventType = {
  category: string;
  description: string;
  venue: string;
  zone: string;
};
export type EventsData = {
  edition: string;
  types: Record<string, EventType>;
  /** UTC second, event, status, local wall time in the event's zone. */
  events: [number, string, string, string][];
  omitted: Record<string, number>;
};

export type Run = {
  id: string;
  family: string;
  format: string | null;
  product: string;
  span: [string | null, string | null];
  assumptions: Record<string, number> | null;
  inputs: string[] | null;
  variants: Record<
    string,
    { trades: number; net_cents: number; net_wins: number }
  >;
};

export type Trades = {
  run: string;
  variant: string;
  tick: number;
  assumptions: Record<string, number> | null;
  signal: number[];
  entry: number[];
  exit: number[];
  side: number[];
  entry_price: number[];
  entry_reference: number[];
  exit_price: number[];
  exit_reference: number[];
  net: number[];
  gross: number[];
  reason: string[];
  phase: string[];
  symbol: string[];
  day: string[];
  ambiguous: number[];
  crossed_unknown: number[];
};

export type Selection = Session & {
  deliveries: Record<string, string>;
  /** Each outright's native volume in this session, known only afterwards. */
  volumes: Record<string, number>;
  tick: number;
  source_manifest: string;
  feature_schema: string;
  selection: {
    reason: string;
    selected: { symbol: string; delivery: string } | null;
    candidates?: {
      symbol: string;
      delivery: string;
      prior_volume: number;
      reason: string;
    }[];
  };
};

const query = (values: Record<string, string | number>) =>
  new URLSearchParams(
    Object.entries(values).map(([k, v]) => [k, String(v)]),
  ).toString();

export const signals = {
  catalog: (signal?: AbortSignal) =>
    api<Record<string, string[]>>("signals/catalog", { signal }),
  timeline: (product: string, signal?: AbortSignal) =>
    api<Timeline>("signals/timeline?" + query({ product }), { signal }),
  window: (
    product: string,
    symbol: string,
    start: number,
    end: number,
    step: number,
    signal?: AbortSignal,
  ) =>
    api<WindowData>(
      "signals/window?" + query({ product, symbol, start, end, step }),
      { signal },
    ),
  events: (
    product: string,
    start: number,
    end: number,
    limit: number,
    signal?: AbortSignal,
  ) =>
    api<EventsData>("signals/events?" + query({ product, start, end, limit }), {
      signal,
    }),
  runs: (product: string, signal?: AbortSignal) =>
    api<Run[]>("signals/runs?" + query({ product }), { signal }),
  trades: (run: string, variant: string, signal?: AbortSignal) =>
    api<Trades>("signals/trades?" + query({ run, variant }), { signal }),
  session: (product: string, day: string, signal?: AbortSignal) =>
    api<Selection>("signals/session?" + query({ product, day }), { signal }),
};

/** The finest bucket that keeps a scheduled span within a bucket budget. */
export function levelFor(levels: number[], seconds: number, budget: number) {
  return levels.find((step) => seconds / step <= budget) ?? levels.at(-1)!;
}
