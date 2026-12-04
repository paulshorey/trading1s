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
  /** Name, unit, description, family. */
  features: [string, string, string, string][];
  /** Outcomes measured after the decision: name, description, unit. */
  labels: [string, string, string][];
  /** Clearing date and the delivery month that became the front on it. */
  rolls: [string, string][];
  ladders: { id: string; title: string; rungs: string[] }[];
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
    api<PanelTimeline>("panel/timeline?" + query({ product }), { signal }),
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
