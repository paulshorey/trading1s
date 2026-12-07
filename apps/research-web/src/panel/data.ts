import { api } from "@/api";
import type { Column, EventsData } from "@/signals/data";

export type PanelSession = { day: string; segments: [number, number][] };

export type PanelTimeline = {
  product: string;
  panel: string;
  /** Changes when the panel is rebuilt. A window carries the revision it was read from. */
  revision: string;
  start: string;
  end: string;
  calendar_edition: string;
  tick: number;
  levels: number[];
  bucket_limit: number;
  column_limit: number;
  sessions: PanelSession[];
  /** Name, unit, description, family and how the chart draws it. */
  features: [string, string, string, string, Display][];
  /** Frames in minutes whose confirmed price pivots the panel stores. */
  pivot_frames: number[];
  /** Outcomes measured after the decision: name, description, unit. */
  labels: [string, string, string][];
  /** Clearing date and the delivery month that became the front on it. */
  rolls: [string, string][];
  ladders: { id: string; title: string; rungs: string[] }[];
};

/** A sign of -1, 0 or +1 and a 0/1 flag are strip rows; the rest are lines. */
export type Display = "flag" | "sign" | "index" | "clock" | "share" | "line";

/** Confirmed at, extreme at, side (+1 high), the extreme close, and the class: +1 higher,
 * -1 lower, 0 equal, 2 first of its segment. */
export type PanelPivot = [number, number, 1 | -1, number, number];

export type PanelPivots = {
  frame: number;
  revision: string;
  count: number;
  /** Null when more pivots fall in the range than were asked for. */
  pivots: PanelPivot[] | null;
};

export type PanelWindow = {
  start: number;
  end: number;
  step: number;
  product: string;
  panel: string;
  revision: string;
  t: number[];
  quality?: number[];
  o?: Column;
  h?: Column;
  l?: Column;
  c?: Column;
  v?: Column;
  columns: Record<string, Column>;
  labels: Record<string, Column>;
  /** Ladder, then rung: -1, 0 or +1 at each bucket's last minute. */
  ladders: Record<string, Record<string, Column>>;
  /** With a condition: the share of each bucket's minutes where it is defined that it held. */
  match?: Column;
  /** With a condition: the start of each bucket's first minute, which bounds its shading. */
  match_start?: number[];
  condition?: string;
};

export type PanelFound = {
  revision: string;
  /** End of the first minute of the run found, and of its last minute. */
  at: number | null;
  until: number | null;
  /** Scheduled minutes in the run found: it continues across a scheduled closure. */
  length?: number;
  condition?: string;
  runs?: number;
  minutes?: number;
  defined?: number;
};

/** One group of decisions: moves and cost in the horizon's volatility units. */
export type OutcomeStats = {
  rows: number;
  dates: number;
  mean?: number | null;
  mean_se?: number | null;
  /** Share of the moves that were not flat that rose. */
  up?: number | null;
  up_se?: number | null;
  flat?: number | null;
  cost?: number | null;
  /** Mean log of realized volatility over the horizon to the decision's volatility scale. */
  volatility?: number | null;
};

export type OutcomePair = { match: OutcomeStats; base: OutcomeStats };

export type OutcomeCard = {
  condition: string;
  span: "play" | "check";
  years: string;
  entry: string;
  every: number;
  products: string[];
  skipped: Record<string, string[]>;
  decisions: number;
  matches: number;
  dates: number;
  horizons: Record<string, OutcomePair>;
  /** The horizon first broken down; `by_year` and `by_product` hold every horizon. */
  detail: number;
  by_year: Record<string, (OutcomePair & { year: number })[]>;
  by_product: Record<string, (OutcomePair & { product: string })[]>;
  look: { number: number; condition_looks: number; condition_checks: number };
  note: string;
};

export type PanelCatalog = Record<
  string,
  { panel: string; start: string; end: string; rows: number }
>;

export type PanelStudy = {
  id: string;
  study: "bracket" | "volatility";
  study_id: string;
  summary_sha256: string;
  trace_version: number;
  created_at: string;
  products: string[];
  options: Record<string, string | number | boolean | null>;
  test_years: number[];
  rows: number;
  headline: Record<string, number | boolean | null>;
};

export type PanelStudies = {
  product: string;
  panel: string;
  revision: string;
  studies: PanelStudy[];
};

export type BracketDecisions = {
  t: number[];
  entry_t: number[];
  exit_t: number[];
  side: number[];
  take: number[];
  ledger: number[];
  hit: number[];
  forecast: (number | null)[];
  chance: (number | null)[];
  cost: (number | null)[];
  gross: (number | null)[];
  net: (number | null)[];
  usd: (number | null)[];
  decision_price: (number | null)[];
  entry_price: (number | null)[];
  stop_price: (number | null)[];
  target_price: (number | null)[];
  exit_price: (number | null)[];
};

export type BracketForecastSeries = {
  t: number[];
  forecast: (number | null)[];
  cost: (number | null)[];
  actual: (number | null)[];
  take: number[];
  count: number;
  stride: number;
};

export type LedgerEquity = {
  t: number[];
  entry_t: number[];
  trade_usd: (number | null)[];
  cum_usd: (number | null)[];
  trades: number;
  net_usd: number;
  drawdown_usd: number;
};

export type BracketTrace = {
  product: string;
  panel?: string;
  revision: string;
  run: string;
  stale?: boolean;
  digest_changed?: boolean;
  study?: "bracket";
  study_id?: string;
  summary_sha256?: string;
  trace_version?: number;
  options?: Record<string, string | number | boolean | null>;
  headline?: Record<string, number | boolean | null>;
  count?: number;
  total?: number;
  decisions?: BracketDecisions | null;
  forecast_series?: BracketForecastSeries;
  equity?: LedgerEquity;
};

export type VolatilityTrace = {
  product: string;
  panel?: string;
  revision: string;
  run: string;
  stale?: boolean;
  digest_changed?: boolean;
  study?: "volatility";
  study_id?: string;
  summary_sha256?: string;
  trace_version?: number;
  options?: Record<string, string | number | boolean | null>;
  headline?: Record<string, number | boolean | null>;
  count?: number;
  total?: number;
  horizon?: number;
  series?: {
    t: number[];
    forecast: (number | null)[];
    clock: (number | null)[];
    actual: (number | null)[];
    count: number;
    stride: number;
  };
};

export type PanelTrace = BracketTrace | VolatilityTrace;

const query = (values: Record<string, string | number>) =>
  new URLSearchParams(
    Object.entries(values).map(([k, v]) => [k, String(v)]),
  ).toString();

export const panels = {
  catalog: (signal?: AbortSignal) =>
    api<PanelCatalog>("panel/catalog", { signal }),
  timeline: (product: string, signal?: AbortSignal) =>
    api<PanelTimeline>("panel/timeline?" + query({ product }), { signal }).then(
      // An API from before stored pivots sends no frames.
      (timeline) => ({
        ...timeline,
        pivot_frames: timeline.pivot_frames ?? [],
      }),
    ),
  window: (
    product: string,
    start: number,
    end: number,
    step: number,
    columns: string[],
    labels: string[],
    /** The timeline's revision. A rebuilt panel answers with its own and no buckets. */
    revision: string,
    where: string,
    signal?: AbortSignal,
  ) =>
    api<PanelWindow>(
      "panel/window?" +
        query({
          product,
          start,
          end,
          step,
          columns: columns.join(","),
          labels: labels.join(","),
          revision,
          ...(where ? { where } : {}),
        }),
      { signal },
    ),
  find: (
    product: string,
    where: string,
    from: { after: number } | { before: number },
    revision: string,
    signal?: AbortSignal,
  ) =>
    api<PanelFound>(
      "panel/find?" + query({ product, where, revision, ...from }),
      { signal },
    ),
  /** Reads outcomes, so the server records it as a look. */
  outcomes: (
    products: string[],
    where: string,
    span: "play" | "check",
    entry: "next_open" | "close",
    /** The revision drawn for the first product: a rebuilt panel refuses the card. */
    revision: string,
    /** Names this read: a retry after a lost answer reuses it and is not logged again. */
    read: string,
  ) =>
    api<OutcomeCard>(
      "panel/outcomes?" +
        query({
          products: products.join(","),
          where,
          span,
          entry,
          revision,
          read,
        }),
      // The server records looks only from a request carrying this header.
      { method: "POST", headers: { "X-Research-Client": "research-web" } },
    ),
  pivots: (
    product: string,
    start: number,
    end: number,
    frame: number,
    limit: number,
    revision: string,
    signal?: AbortSignal,
  ) =>
    api<PanelPivots>(
      "panel/pivots?" + query({ product, start, end, frame, limit, revision }),
      { signal },
    ),
  events: (
    product: string,
    start: number,
    end: number,
    limit: number,
    signal?: AbortSignal,
  ) =>
    api<EventsData>("panel/events?" + query({ product, start, end, limit }), {
      signal,
    }),
  studies: (product: string, revision: string, signal?: AbortSignal) =>
    api<PanelStudies>("panel/studies?" + query({ product, revision }), {
      signal,
    }),
  trace: <T extends PanelTrace>(
    product: string,
    run: string,
    start: number,
    end: number,
    revision: string,
    digest: string,
    limit: number,
    signal?: AbortSignal,
  ) =>
    api<T>(
      "panel/trace?" +
        query({ product, run, start, end, revision, digest, limit }),
      { signal },
    ),
};
