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
};

export type PanelCatalog = Record<
  string,
  { panel: string; start: string; end: string; rows: number }
>;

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
        }),
      { signal },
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
};
