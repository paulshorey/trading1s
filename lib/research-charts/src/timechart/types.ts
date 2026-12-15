export type Num = number | null;
export type Series = ArrayLike<Num>;
export type View = { u0: number; u1: number };

export type MarkerShape =
  | "up"
  | "down"
  | "circle"
  | "diamond"
  | "cross"
  | "square";

export type Marker = {
  t: number;
  y: number;
  shape: MarkerShape;
  color: string;
  size?: number;
  hollow?: boolean;
  text?: string;
  /** Earliest UTC second when this marker is causally known; hidden whenever the painted right edge is earlier. */
  knownAt?: number;
  data?: unknown;
};
export type Band = { t0: number; t1: number; color: string; data?: unknown };
export type Box = Band & {
  y0: number;
  y1: number;
  stroke?: string;
  dash?: number[];
};
export type Segment = {
  t0: number;
  y0: number;
  t1: number;
  y1: number;
  color: string;
  width?: number;
  dash?: number[];
  /** Earliest UTC second when this segment is causally known; hidden whenever the painted right edge is earlier. */
  knownAt?: number;
};
export type VLine = {
  t: number;
  color: string;
  dash?: number[];
  label?: string;
  /** Higher-priority lines paint on top and win label overlap pruning (default 0). */
  priority?: number;
  data?: unknown;
};

/** Bucket series share `t`, each bucket's final second, and `step`, its width in seconds. */
export type Layer =
  | {
      type: "candles";
      t: number[];
      o: Series;
      h: Series;
      l: Series;
      c: Series;
      step: number;
      up: string;
      down: string;
    }
  | {
      type: "line";
      t: number[];
      y: Series;
      color: string;
      width?: number;
      dash?: number[];
      /** Break the line where consecutive points are further apart, in seconds. */
      gap?: number;
      /** Draw a level held over each bucket instead of joining points. Needs `step`. */
      stepped?: boolean;
      step?: number;
      /** Leave this series out of the automatic value range. */
      free?: boolean;
    }
  | {
      type: "bars";
      t: number[];
      y: Series;
      step: number;
      color: string | ((index: number) => string);
    }
  | {
      type: "strips";
      t: number[];
      /** Optional exact bucket start timestamps; overrides `step` for left edges. */
      starts?: number[];
      step: number;
      rows: {
        label: string;
        color(index: number, rightEdgeT?: number): string | null;
      }[];
    }
  | { type: "bands"; items: Band[] }
  | { type: "boxes"; items: Box[] }
  | { type: "segments"; items: Segment[] }
  | { type: "markers"; items: Marker[]; scale?: boolean }
  | {
      type: "hlines";
      items: { y: number; color: string; dash?: number[]; label?: string }[];
    };

export type LegendItem = { label: string; value?: string; color?: string };

export type Pane = {
  id: string;
  title: string;
  /** Share of the free height. Ignored when `height` fixes the pane in pixels. */
  weight?: number;
  height?: number;
  /** Pixels kept clear at the top for controls drawn over the pane. */
  inset?: number;
  range?: [number, number];
  /** With an automatic range: never zoom the values in closer than this span. */
  minSpan?: number;
  /** With an automatic range: never show values outside these limits. */
  bounds?: [number, number];
  ticks?: number[];
  format?: (value: number) => string;
  layers: Layer[];
  /** Lines restricted to this pane, combined with chart-wide lines. */
  vlines?: VLine[];
  /** Values shown beside the title for the bucket under the cursor (and optional pointer timestamp). */
  legend?: (index: number | null, cursorT?: number | null) => LegendItem[];
};

export type Hit = { data: unknown; x: number; y: number };

export type Cursor = {
  t: number;
  /** Index into the snapping series of the bucket under the cursor. */
  index: number | null;
  x: number;
  y: number;
  pane: string | null;
  value: number | null;
  hits: Hit[];
};

export type Content = {
  panes: Pane[];
  vlines?: VLine[];
  bands?: Band[];
  /** Bucket end times the cursor snaps to. */
  snap?: number[];
  /** Optional exact bucket start timestamps for cursor hit-testing and highlighting. */
  snapStarts?: number[];
  snapStep?: number;
};

export type Theme = {
  surface: string;
  grid: string;
  border: string;
  text: string;
  muted: string;
  crosshair: string;
  font: string;
};
