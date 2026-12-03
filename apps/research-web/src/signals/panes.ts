import type {
  Band,
  Box,
  Content,
  Layer,
  LegendItem,
  Marker,
  Pane,
  Segment,
  TradingAxis,
  VLine,
} from "@lib/research-charts";
import type {
  Column,
  EventsData,
  Pivot,
  Timeline,
  Trades,
  WindowData,
} from "@/signals/data";
import { compact, fixed, signed, title } from "@/signals/format";

// Identity colors for the three timeframes and a polarity pair, validated together on the
// chart surface for colour-vision separation.
export const FRAME_COLORS = ["#d28e05", "#338ced", "#e24d8b"];
export const UP = "#00a888";
export const DOWN = "#eb6263";
export const FLAT = "#3b4852";
export const WARN = "#fbb315";
export const SERIOUS = "#f18a59";
export const VIOLET = "#9887ef";
const NAMES = ["fast", "middle", "slow"];
// Pixels of loaded range per confirmation below which pivots would hide their own series.
const PIVOT_ROOM = 9;

export const STRIP_GROUPS = {
  price_trend: "Price trend",
  rsi_trend: "RSI trend",
  agreement: "Price and RSI trend agreement",
  volume_direction: "Volume-confirmed direction",
  consolidating: "Consolidating",
  breach: "Opposing breach",
  invalidated: "Trend invalidated",
  eligible: "Eligible decision",
} as const;
export type StripGroup = keyof typeof STRIP_GROUPS;

export const EXTRA_PANES = {
  returns: "Close change (ATR)",
  relvol: "Relative volume",
  scale: "Pivot scale ratio",
  distance: "Support distance (ATR)",
  rsi_change: "RSI change (points)",
  atr: "ATR (price)",
} as const;
export type ExtraPane = keyof typeof EXTRA_PANES;

export const EVENT_COLORS: Record<string, string> = {
  central_bank: VIOLET,
  macro_release: "#6f9bd1",
  market_halt: DOWN,
  contract_expiry: WARN,
  first_notice: WARN,
  energy_report: SERIOUS,
  settlement: "#7f8f9a",
};
const QUIET_EVENTS = new Set(["venue_session", "pit_session", "fix"]);

export type Settings = {
  zone: string;
  resolution: number | "auto";
  rsi: "split" | "combined" | "off";
  /** Fit the RSI panes to the visible values instead of the whole 0–100 scale. */
  rsiFit: boolean;
  volume: boolean;
  pivots: boolean[];
  levels: boolean[];
  trend: number | null;
  strips: Record<StripGroup, boolean>;
  panes: Record<ExtraPane, boolean>;
  events: Record<string, boolean>;
  sessions: boolean;
  trades: boolean;
  brackets: boolean;
  equity: boolean;
  inspector: boolean;
};

export const DEFAULTS: Settings = {
  zone: "UTC",
  resolution: "auto",
  rsi: "split",
  rsiFit: true,
  volume: true,
  pivots: [false, true, true],
  levels: [false, true, false],
  trend: 1,
  strips: {
    price_trend: true,
    rsi_trend: true,
    agreement: true,
    volume_direction: false,
    consolidating: false,
    breach: false,
    invalidated: true,
    eligible: true,
  },
  panes: {
    returns: false,
    relvol: false,
    scale: false,
    distance: false,
    rsi_change: false,
    atr: false,
  },
  events: {},
  sessions: true,
  trades: true,
  brackets: true,
  equity: true,
  inspector: false,
};

export const eventShown = (settings: Settings, category: string) =>
  settings.events[category] ?? !QUIET_EVENTS.has(category);

export const short = (frame: string) => frame.split("@")[0];

export type Hover =
  | {
      kind: "pivot";
      marker: Marker;
      frame: string;
      series: "price" | "rsi";
      pivot: Pivot;
    }
  | { kind: "trade"; marker?: Marker; index: number }
  | { kind: "event"; event: EventsData["events"][number] }
  | { kind: "session"; day: string }
  | { kind: "roll"; day: string; from: string; to: string };

const polarity = (v: number | null | undefined, alpha = "") =>
  v == null ? null : v > 0 ? UP + alpha : v < 0 ? DOWN + alpha : FLAT;
const flag = (color: string) => (v: number | null | undefined) =>
  v == null ? null : v ? color : "#222c33";
const trendWord = (v: number | null | undefined) =>
  v == null ? "—" : v > 0 ? "up" : v < 0 ? "down" : "mixed";

function classText(pivot: Pivot) {
  const [, , side, , cls] = pivot;
  if (cls === 2) return "";
  if (cls === 0) return side > 0 ? "EH" : "EL";
  return (cls > 0 ? "H" : "L") + (side > 0 ? "H" : "L");
}

/** Runs of one value, as bands from each run's first bucket open to its last close. */
function runs(
  t: number[],
  step: number,
  values: ArrayLike<number | null | undefined>,
  color: (v: number) => string | null,
) {
  const bands: Band[] = [];
  let current: Band | null = null;
  let held: number | null = null;
  for (let i = 0; i < t.length; i++) {
    const v = values[i] ?? null;
    const joined = i > 0 && t[i] - t[i - 1] <= step * 1.5;
    if (current && v === held && joined) {
      current.t1 = t[i];
      continue;
    }
    current = null;
    held = v;
    const fill = v == null ? null : color(v);
    if (fill)
      bands.push((current = { t0: t[i] - step, t1: t[i], color: fill }));
  }
  return bands;
}

export type Built = { content: Content; notes: string[] };

export function buildContent(input: {
  timeline: Timeline;
  axis: TradingAxis;
  data: WindowData | null;
  settings: Settings;
  trades: Trades | null;
  selected: number | null;
  /** The decision second held in the inspector. */
  pinned: number | null;
  events: EventsData | null;
  symbol: string;
  inset: number;
  /** Plot width in pixels, which bounds how many annotations stay legible. */
  width: number;
}): Built {
  const { timeline, data, settings, trades, events, selected } = input;
  const notes: string[] = [];
  const frames = timeline.frames.map((f) => f.name);
  const vlines: VLine[] = [];
  const empty = { panes: [], vlines } satisfies Content;
  if (!data || !data.t.length || !data.c)
    return { content: { ...empty, panes: [blank(input.inset)] }, notes };

  const t = data.t;
  const step = data.step;
  const gap = step >= 86400 ? Infinity : Math.max(step * 1.5, 90);
  // Enough decimals to write a price on the tick grid exactly (ZN trades in 64ths).
  let digits = 0;
  while (
    digits < 6 &&
    Math.abs(
      timeline.tick * 10 ** digits - Math.round(timeline.tick * 10 ** digits),
    ) > 1e-9
  )
    digits++;
  const price = (v: number | null | undefined) => fixed(v, digits);
  const frame = (i: number) => data.frames[frames[i]] ?? {};
  const structure = (i: number, field: string) =>
    data.structure?.[`${NAMES[i]}_${field}`];
  const dayOf = sessionIndex(data);
  // The loaded range is wider than the view by the fetch padding on each side.
  const pivotLimit = (input.width * 2.2) / PIVOT_ROOM;

  // Price
  const priceLayers: Layer[] = [];
  const unknown = runs(t, step, data.quality ?? [], (q) =>
    q === 2 ? "rgba(147,161,170,0.14)" : null,
  );
  if (unknown.length) {
    priceLayers.push({ type: "bands", items: unknown });
    notes.push("Grey bands mark buckets with unknown vendor coverage.");
  }
  if (settings.trend !== null) {
    const index = settings.trend;
    priceLayers.push({
      type: "bands",
      items: runs(t, step, frame(index).price_trend ?? [], (v) =>
        v > 0 ? UP + "14" : v < 0 ? DOWN + "14" : null,
      ),
    });
    const latched = structure(index, "trend_invalidated");
    if (latched)
      priceLayers.push({
        type: "bands",
        items: runs(t, step, latched, (v) => (v ? WARN + "16" : null)),
      });
  }
  priceLayers.push({
    type: "candles",
    t,
    step,
    o: data.o!,
    h: data.h!,
    l: data.l!,
    c: data.c!,
    up: UP,
    down: DOWN,
  });
  frames.forEach((_, i) => {
    if (!settings.levels[i]) return;
    for (const key of ["price_high_level", "price_low_level"])
      priceLayers.push({
        type: "line",
        t,
        y: frame(i)[key] ?? [],
        color: FRAME_COLORS[i] + "cc",
        width: 1,
        stepped: true,
        step,
        free: true,
      });
  });
  frames.forEach((name, i) => {
    if (!settings.pivots[i]) return;
    const set = data.pivots[name]?.price;
    if (!set) return;
    if (!set.events || set.count > pivotLimit) {
      notes.push(
        `${short(name)} price pivots hidden: ${set.count.toLocaleString()} confirmed in the loaded range. Zoom in.`,
      );
      return;
    }
    priceLayers.push(
      ...pivotLayers(
        set.events,
        name,
        "price",
        FRAME_COLORS[i],
        pivotLimit / 5,
      ),
    );
  });

  // Trades
  let tradeCount = 0;
  if (trades && settings.trades) {
    const from = lowerBound(trades.entry, data.start - 86400 * 4);
    const indices: number[] = [];
    // Only trades in the delivery drawn: an outright shows its own, and the front a trade
    // whose entry and exit both fall in sessions where its contract is the front.
    const only = data.symbol === "front" ? null : data.symbol;
    const opens = timeline.sessions.map((s) => s.segments[0][0]);
    // The front of the published session whose scheduled segments hold `t`, if any.
    const frontAt = (t: number) => {
      const session = timeline.sessions[lowerBound(opens, t + 1) - 1];
      return session?.segments.some(([a, b]) => a <= t && t < b)
        ? session.front
        : undefined;
    };
    for (
      let i = from;
      i < trades.entry.length && trades.entry[i] <= data.end;
      i++
    )
      if (
        trades.exit[i] >= data.start &&
        (only
          ? trades.symbol[i] === only
          : frontAt(trades.entry[i]) === trades.symbol[i] &&
            frontAt(trades.exit[i]) === trades.symbol[i])
      )
        indices.push(i);
    tradeCount = indices.length;
    if (tradeCount > 2500)
      notes.push(
        `${tradeCount.toLocaleString()} trades in the loaded range. Zoom in to draw them on price.`,
      );
    else priceLayers.push(...tradeLayers(trades, indices, settings, selected));
  }

  const panes: Pane[] = [
    {
      id: "price",
      // The delivery these buckets came from, which lags a just-changed choice until it loads.
      title: data.symbol === "front" ? "Front" : data.symbol,
      weight: 5,
      inset: input.inset,
      layers: priceLayers,
      legend: (i) => {
        if (i === null) return [];
        const items: LegendItem[] = [
          { label: dayOf(i), color: undefined },
          { label: "O", value: price(data.o![i]) },
          { label: "H", value: price(data.h![i]) },
          { label: "L", value: price(data.l![i]) },
          { label: "C", value: price(data.c![i]) },
        ];
        if (data.quality?.[i] === 1) items.push({ label: "no prints" });
        if (data.quality?.[i] === 2) items.push({ label: "unknown coverage" });
        frames.forEach((name, f) => {
          if (settings.levels[f])
            items.push({
              label: `${short(name)} high/low`,
              value: `${price(frame(f).price_high_level?.[i])} / ${price(frame(f).price_low_level?.[i])}`,
              color: FRAME_COLORS[f],
            });
        });
        return items;
      },
    },
  ];

  if (settings.volume)
    panes.push({
      id: "volume",
      title: "Volume",
      weight: 0.75,
      format: compact,
      layers: [
        {
          type: "bars",
          t,
          step,
          y: data.v!,
          color: (i) =>
            ((data.c![i] ?? 0) >= (data.o![i] ?? 0) ? UP : DOWN) + "b0",
        },
      ],
      legend: (i) =>
        i === null
          ? []
          : [
              { label: "contracts", value: compact(data.v![i]) },
              ...frames.map((name, f) => ({
                label: `${short(name)} rel`,
                value: fixed(frame(f).relative_volume?.[i]),
                color: FRAME_COLORS[f],
              })),
            ],
    });

  // RSI
  const rsiLayers = (i: number): Layer[] => {
    const layers: Layer[] = [
      {
        type: "line",
        t,
        y: frame(i).rsi ?? [],
        color: FRAME_COLORS[i],
        width: 1.6,
        gap,
      },
    ];
    if (settings.levels[i])
      for (const key of ["rsi_high_level", "rsi_low_level"])
        layers.push({
          type: "line",
          t,
          y: frame(i)[key] ?? [],
          color: FRAME_COLORS[i] + "88",
          width: 1,
          stepped: true,
          step,
        });
    const set = data.pivots[frames[i]]?.rsi;
    if (settings.pivots[i] && set?.events && set.count <= pivotLimit)
      layers.push(
        ...pivotLayers(
          set.events,
          frames[i],
          "rsi",
          FRAME_COLORS[i],
          pivotLimit / 5,
        ),
      );
    else if (settings.pivots[i] && set?.count)
      notes.push(
        `${short(frames[i])} RSI pivots hidden: ${set.count.toLocaleString()} in the loaded range. Zoom in.`,
      );
    return layers;
  };
  const guides: Layer = {
    type: "hlines",
    items: [30, 50, 70].map((y) => ({ y, color: "#2b3740", dash: [3, 4] })),
  };
  const rsiScale: Partial<Pane> = settings.rsiFit
    ? { minSpan: 24, bounds: [0, 100] }
    : { range: [0, 100], ticks: [30, 50, 70] };
  const rsiLegend = (i: number, index: number): LegendItem[] => [
    {
      label: short(frames[i]),
      value: fixed(frame(i).rsi?.[index]),
      color: FRAME_COLORS[i],
    },
    { label: "trend", value: trendWord(frame(i).rsi_trend?.[index]) },
  ];
  if (settings.rsi === "split")
    frames.forEach((name, i) =>
      panes.push({
        id: "rsi:" + name,
        title: `RSI ${name}`,
        weight: 1.15,
        ...rsiScale,
        format: (v) => v.toFixed(0),
        layers: [guides, ...rsiLayers(i)],
        legend: (index) => {
          if (index === null) return [];
          const age = frame(i).age?.[index];
          return [
            ...rsiLegend(i, index).map((item, k) =>
              k ? item : { ...item, label: "value" },
            ),
            { label: "as of", value: age == null ? "—" : `−${age}s` },
            {
              label: "high/low",
              value: `${fixed(frame(i).rsi_high_level?.[index], 1)} / ${fixed(frame(i).rsi_low_level?.[index], 1)}`,
            },
          ];
        },
      }),
    );
  else if (settings.rsi === "combined")
    panes.push({
      id: "rsi",
      title: "RSI",
      weight: 1.8,
      ...rsiScale,
      format: (v) => v.toFixed(0),
      layers: [guides, ...frames.flatMap((_, i) => rsiLayers(i))],
      legend: (index) =>
        index === null ? [] : frames.map((_, i) => rsiLegend(i, index)[0]),
    });

  // Continuous model inputs
  const lines = (
    id: ExtraPane,
    column: (i: number) => Column | undefined,
    zero: number | null,
    places = 2,
  ) => {
    if (!settings.panes[id]) return;
    const series = frames.map((_, i) => column(i));
    if (series.every((s) => !s)) {
      notes.push(`${EXTRA_PANES[id]} is not published for this range.`);
      return;
    }
    panes.push({
      id,
      title: EXTRA_PANES[id],
      weight: 1,
      layers: [
        ...(zero === null
          ? []
          : [
              {
                type: "hlines",
                items: [{ y: zero, color: "#3b4852" }],
              } as Layer,
            ]),
        ...series.flatMap((y, i) =>
          y
            ? [
                {
                  type: "line",
                  t,
                  y,
                  color: FRAME_COLORS[i],
                  width: 1.4,
                  gap,
                } as Layer,
              ]
            : [],
        ),
      ],
      legend: (index) =>
        index === null
          ? []
          : frames.map((name, i) => ({
              label: short(name),
              // A value measured from zero carries its sign. A ratio does not.
              value: (zero === 0 ? signed : fixed)(series[i]?.[index], places),
              color: FRAME_COLORS[i],
            })),
    });
  };
  lines("returns", (i) => frame(i).ret_atr, 0);
  lines("relvol", (i) => frame(i).relative_volume, 1);
  lines("scale", (i) => frame(i).pivot_scale_ratio, 1);
  lines("distance", (i) => structure(i, "support_distance_atr"), 0);
  lines("rsi_change", (i) => structure(i, "rsi_change_points"), 0, 1);
  lines("atr", (i) => frame(i).atr, null, Math.min(6, digits + 1));

  // Equity of the selected portfolio
  if (trades && settings.equity && trades.exit.length) {
    // An exit at the bar open is known then; one inferred from the bar's range only once
    // that one-second bar has completed.
    const known = (i: number) =>
      trades.exit[i] + (trades.phase[i] === "intrabar" ? 1 : 0);
    const order = trades.exit
      .map((_, i) => i)
      .sort((a, b) => known(a) - known(b));
    const at = order.map(known);
    const equity: number[] = [];
    // Each closed trade is a step: hold the total until the next exit.
    const steps = { t: [] as number[], y: [] as number[] };
    let total = 0;
    for (const i of order) {
      steps.t.push(known(i), known(i));
      steps.y.push(total, total + trades.net[i]);
      equity.push((total += trades.net[i]));
    }
    panes.push({
      id: "equity",
      title: `Net P&L · ${trades.variant}`,
      weight: 1,
      format: (v) => compact(v),
      layers: [
        { type: "hlines", items: [{ y: 0, color: "#3b4852" }] },
        { type: "line", t: steps.t, y: steps.y, color: "#c9d4da", width: 1.4 },
      ],
      legend: (index) => {
        if (index === null) return [];
        const k = lowerBound(at, t[index] + 1) - 1;
        return [
          { label: "closed", value: String(k + 1) },
          {
            label: "cumulative",
            value: k < 0 ? "$0" : "$" + Math.round(equity[k]).toLocaleString(),
          },
        ];
      },
    });
  }

  // Discrete model inputs
  const rows: { label: string; color(i: number): string | null }[] = [];
  const perFrame = (
    group: StripGroup,
    label: string,
    column: (i: number) => ArrayLike<number | null> | undefined,
    paint: (v: number | null | undefined) => string | null,
  ) => {
    if (!settings.strips[group]) return;
    frames.forEach((name, i) => {
      const values = column(i);
      if (values)
        rows.push({
          label: `${label} ${short(name)}`,
          color: (k) => paint(values[k]),
        });
    });
  };
  perFrame("price_trend", "price trend", (i) => frame(i).price_trend, polarity);
  perFrame("rsi_trend", "RSI trend", (i) => frame(i).rsi_trend, polarity);
  perFrame(
    "agreement",
    "agree",
    (i) => {
      const a = frame(i).price_trend;
      const b = frame(i).rsi_trend;
      return a && b
        ? a.map((v, k) => (v == null || b[k] == null ? null : v * b[k]!))
        : undefined;
    },
    polarity,
  );
  perFrame(
    "volume_direction",
    "vol dir",
    (i) => frame(i).volume_confirmed_direction,
    polarity,
  );
  perFrame(
    "consolidating",
    "consol",
    (i) => frame(i).consolidating,
    flag(VIOLET),
  );
  perFrame(
    "breach",
    "breach",
    (i) => structure(i, "opposing_breach"),
    flag(SERIOUS),
  );
  perFrame(
    "invalidated",
    "invalid",
    (i) => structure(i, "trend_invalidated"),
    flag(WARN),
  );
  if (settings.strips.eligible && data.eligible)
    rows.push({
      label: "eligible",
      color: (k) => (data.eligible![k] ? "#5d7382" : null),
    });
  if (rows.length)
    panes.push({
      id: "inputs",
      title: "Model inputs",
      height: rows.length * 12 + 2,
      layers: [{ type: "strips", t, step, rows }],
    });

  // Vertical annotations
  const spans = input.axis.spans.filter(
    (s) => s.start >= data.start && s.start <= data.end,
  );
  if (settings.sessions && spans.length <= 45)
    for (const span of spans)
      vlines.push({
        t: span.start,
        color: "#33414b",
        data: { kind: "session", day: span.key ?? "" } satisfies Hover,
      });
  if (data.symbol === "front") {
    let previous: string | null = null;
    for (const session of timeline.sessions) {
      if (previous && session.front && session.front !== previous)
        vlines.push({
          t: session.segments[0][0],
          color: "#c9d4da",
          dash: [6, 3],
          label: `roll → ${session.front}`,
          data: {
            kind: "roll",
            day: session.day,
            from: previous,
            to: session.front,
          } satisfies Hover,
        });
      previous = session.front ?? previous;
    }
  }
  if (events) {
    for (const event of events.events) {
      const category = events.types[event[1]]?.category ?? "";
      if (!eventShown(settings, category)) continue;
      vlines.push({
        t: event[0],
        color:
          (EVENT_COLORS[category] ?? "#5d6b76") +
          (event[2] === "scheduled" ? "" : "aa"),
        dash: [2, 3],
        label: title(event[1]),
        data: { kind: "event", event } satisfies Hover,
      });
    }
    const hidden = Object.keys(events.omitted).length;
    if (hidden)
      notes.push(
        `${hidden} frequent event types are hidden at this range. Zoom in to see them.`,
      );
  }
  if (input.pinned !== null)
    vlines.push({ t: input.pinned, color: "#dfe7ea", label: "pinned" });
  vlines.sort((a, b) => a.t - b.t);
  return { content: { panes, vlines, snap: t, snapStep: step }, notes };
}

function blank(inset: number): Pane {
  return { id: "price", title: "", weight: 1, inset, layers: [] };
}

function sessionIndex(data: WindowData) {
  const edges: number[] = [];
  let total = 0;
  for (const s of data.sessions) edges.push((total += s.rows));
  return (i: number) => {
    const k = Math.min(edges.length - 1, lowerBound(edges, i + 1));
    const s = data.sessions[k];
    return s ? `${s.symbol} · ${s.day}` : "";
  };
}

export function lowerBound(values: ArrayLike<number>, target: number) {
  let lo = 0;
  let hi = values.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (values[mid] < target) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function pivotLayers(
  pivots: Pivot[],
  frame: string,
  series: "price" | "rsi",
  color: string,
  labels: number,
): Layer[] {
  const labelled = pivots.length <= labels;
  const lags: Segment[] = [];
  const marks: Marker[] = [];
  const confirmations: Marker[] = [];
  for (const pivot of pivots) {
    const [confirmed, extreme, side, level] = pivot;
    lags.push({
      t0: extreme,
      y0: level,
      t1: confirmed,
      y1: level,
      color: color + "99",
      dash: [2, 2],
    });
    confirmations.push({
      t: confirmed,
      y: level,
      shape: "circle",
      size: 2,
      color,
      hollow: true,
    });
    const marker: Marker = {
      t: extreme,
      y: level,
      shape: side > 0 ? "down" : "up",
      color,
      size: 4.5,
      text: labelled ? classText(pivot) : undefined,
    };
    marker.data = {
      kind: "pivot",
      marker,
      frame,
      series,
      pivot,
    } satisfies Hover;
    marks.push(marker);
  }
  return [
    { type: "segments", items: lags },
    { type: "markers", items: confirmations },
    { type: "markers", items: marks },
  ];
}

function tradeLayers(
  trades: Trades,
  indices: number[],
  settings: Settings,
  selected: number | null,
): Layer[] {
  const detailed = indices.length <= 160;
  const boxes: Box[] = [];
  const paths: Segment[] = [];
  const marks: Marker[] = [];
  const spec = trades.assumptions;
  for (const i of indices) {
    const side = trades.side[i];
    const won = trades.net[i] > 0;
    const entry = trades.entry_price[i];
    const chosen = i === selected;
    if (
      detailed &&
      settings.brackets &&
      spec?.stop_ticks &&
      spec.target_ticks
    ) {
      const stop = entry - side * spec.stop_ticks * trades.tick;
      const target = entry + side * spec.target_ticks * trades.tick;
      const data = { kind: "trade", index: i } satisfies Hover;
      boxes.push(
        {
          t0: trades.entry[i],
          t1: trades.exit[i],
          y0: entry,
          y1: target,
          color: UP + (chosen ? "38" : "1c"),
          data,
        },
        {
          t0: trades.entry[i],
          t1: trades.exit[i],
          y0: entry,
          y1: stop,
          color: DOWN + (chosen ? "38" : "1c"),
          data,
        },
      );
    }
    paths.push({
      t0: trades.entry[i],
      y0: entry,
      t1: trades.exit[i],
      y1: trades.exit_price[i],
      color: (won ? UP : DOWN) + (detailed ? "" : "aa"),
      width: chosen ? 2.5 : 1.5,
    });
    const open: Marker = {
      t: trades.entry[i],
      y: entry,
      shape: side > 0 ? "up" : "down",
      color: "#e8eef1",
      size: detailed ? 5.5 : 3,
    };
    open.data = { kind: "trade", marker: open, index: i } satisfies Hover;
    const close: Marker = {
      t: trades.exit[i],
      y: trades.exit_price[i],
      shape: "cross",
      color: won ? UP : DOWN,
      size: detailed ? 4 : 2.5,
    };
    close.data = { kind: "trade", marker: close, index: i } satisfies Hover;
    marks.push(open, close);
    if (detailed)
      marks.push({
        t: trades.signal[i],
        y: trades.entry_reference[i],
        shape: "diamond",
        color: "#e8eef1",
        size: 2.5,
        hollow: true,
      });
  }
  return [
    { type: "boxes", items: boxes },
    { type: "segments", items: paths },
    { type: "markers", items: marks },
  ];
}
