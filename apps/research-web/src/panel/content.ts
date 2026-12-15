import { PRICE_CANDLE } from "@lib/research-charts";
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
import type { EventsData } from "@/signals/data";
import {
  compact,
  duration,
  fixed,
  signed,
  tickDigits,
  title,
} from "@/signals/format";
import {
  DOWN,
  EVENT_COLORS,
  FLAT,
  lowerBound,
  SERIOUS,
  UP,
  WARN,
} from "@/signals/panes";
import type {
  BracketTrace,
  Display,
  PanelPivot,
  PanelPivots,
  PanelTimeline,
  PanelWindow,
  VolatilityTrace,
} from "@/panel/data";
import { unitName } from "@/units";

export type StudySettings = {
  bracket: string;
  volatility: string;
  decisions: boolean;
  brackets: boolean;
  bracketForecast: boolean;
  equity: boolean;
  volForecast: boolean;
};

export const STUDY_DEFAULTS: StudySettings = {
  bracket: "",
  volatility: "",
  decisions: true,
  brackets: true,
  bracketForecast: true,
  equity: true,
  volForecast: true,
};

export type PanelSettings = {
  zone: string;
  resolution: number | "auto";
  volume: boolean;
  columns: string[];
  /** Outcomes measured after the decision. Drawn apart from the inputs. */
  labels: string[];
  ladders: Record<string, boolean>;
  /** The frame in minutes whose confirmed price pivots are drawn on price, 0 for none. */
  pivots: number;
  events: boolean;
  sessions: boolean;
  /** A condition on the inputs, such as `mom_60 > 0; rsi_15 < 40`, shaded where it held. */
  where: string;
  study: StudySettings;
};

export const PANEL_DEFAULTS: PanelSettings = {
  zone: "America/Chicago",
  resolution: "auto",
  volume: true,
  columns: ["rsi_15", "mom_60"],
  labels: [],
  ladders: {
    momentum: true,
    rsi: true,
    range: false,
    pivot: true,
    rsi_pivot: true,
    structure: true,
  },
  pivots: 60,
  events: true,
  sessions: true,
  where: "",
  study: STUDY_DEFAULTS,
};

const LINE = "#338ced";
const PIVOT = "#c9a0ff";
/** Pivots are labelled HH, HL, LH or LL when no more than this many are drawn. */
const PIVOT_LABELS = 120;
const GUIDE = "#3b4852";
const MATCH = "#38bdf8";
/** More roll markers than this in the loaded range would bury the chart. */
const ROLL_LIMIT = 16;

const SHORT: Record<string, string> = {
  momentum: "mom",
  rsi: "RSI",
  range: "range",
  pivot: "pivot",
  rsi_pivot: "RSI pivot",
  structure: "steps",
};

export const frameName = (minutes: number) =>
  minutes % 60 ? `${minutes}m` : `${minutes / 60}h`;

/** How an outcome or an input drawn as a line is shaped. */
function form(unit: string, display: Display | undefined) {
  if (display === "index" || unit === "index_0_100")
    return {
      range: [0, 100] as [number, number],
      guides: [30, 50, 70],
      show: fixed,
    };
  if (display === "clock" || unit === "seconds")
    return { guides: [], show: (v: number | null | undefined) => duration(v) };
  if (display === "share")
    return { range: [0, 1] as [number, number], guides: [0.5], show: fixed };
  if (display === "flag" || display === "sign" || unit === "flag")
    return {
      range: [0, 1] as [number, number],
      guides: [],
      show: (v: number | null | undefined) => fixed(v, 0),
    };
  if (unit === "bracket_result")
    return {
      range: [-1, 1] as [number, number],
      guides: [0],
      show: (v: number | null | undefined) =>
        v == null ? "—" : v > 0 ? "target" : v < 0 ? "stop" : "neither",
    };
  return { guides: [0], show: signed };
}

export function buildPanelContent(input: {
  timeline: PanelTimeline;
  axis: TradingAxis;
  data: PanelWindow | null;
  settings: PanelSettings;
  pivots: PanelPivots | null;
  events: EventsData | null;
  bracketTrace?: BracketTrace | null;
  volTrace?: VolatilityTrace | null;
  visibleRange?: [number, number] | null;
  inset: number;
  format(t: number, kind: "full" | "date"): string;
}): { content: Content; notes: string[] } {
  const {
    timeline,
    data,
    settings,
    events,
    pivots,
    bracketTrace,
    volTrace,
    visibleRange,
  } = input;
  const notes: string[] = [];
  if (!data || !data.t.length)
    return {
      content: {
        panes: [
          { id: "price", title: "Front", inset: input.inset, layers: [] },
        ],
      },
      notes,
    };
  const { t, step } = data;
  const gap = step >= 86400 ? Infinity : Math.max(step * 1.5, 90);
  const units = new Map(timeline.features.map(([name, unit]) => [name, unit]));
  const displays = new Map(
    timeline.features.map(([name, , , , display]) => [name, display]),
  );
  const outcomes = new Map(
    timeline.labels.map(([name, , unit]) => [name, unit]),
  );
  const digits = tickDigits(timeline.tick);
  const price = (v: number | null | undefined) => fixed(v, digits);

  const panes: Pane[] = [
    {
      id: "price",
      title: "Front",
      weight: 5,
      inset: input.inset,
      layers: [
        {
          type: "candles",
          t,
          step,
          o: data.o!,
          h: data.h!,
          l: data.l!,
          c: data.c!,
          up: PRICE_CANDLE,
          down: PRICE_CANDLE,
        },
        ...pivotLayers(pivots, settings.pivots, notes),
        ...studyDecisionLayers(
          bracketTrace ?? null,
          settings.study,
          notes,
          visibleRange ?? null,
        ),
      ],
      legend: (i) => {
        if (i === null) return [];
        const items: LegendItem[] = [
          { label: input.format(t[i], step >= 86400 ? "date" : "full") },
          { label: "O", value: price(data.o![i]) },
          { label: "H", value: price(data.h![i]) },
          { label: "L", value: price(data.l![i]) },
          { label: "C", value: price(data.c![i]) },
        ];
        if (data.quality?.[i] === 1) items.push({ label: "no prints" });
        if (data.quality?.[i] === 2) items.push({ label: "unknown coverage" });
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
      legend: (i) => {
        if (i === null) return [];
        // Unknown minutes add nothing, so the total of a bucket that holds one is partial.
        const partial = data.quality?.[i] === 2 && data.v![i] != null;
        return [
          {
            label: partial ? "volume of the known minutes" : "volume",
            value: data.v![i] == null ? "unknown" : compact(data.v![i]),
          },
        ];
      },
    });

  const line = (
    id: string,
    heading: string,
    name: string,
    unit: string,
    color: string,
  ) => {
    const outcome = id.startsWith("out:");
    const y = outcome ? data.labels[name] : data.columns[name];
    if (!y) return;
    const shape = form(unit, outcome ? undefined : displays.get(name));
    panes.push({
      id,
      title: heading,
      weight: 1,
      range: shape.range,
      ticks: shape.range ? shape.guides : undefined,
      format:
        unit === "seconds"
          ? (v) => duration(v)
          : shape.range?.[1] === 1
            ? (v) => v.toFixed(1)
            : undefined,
      layers: [
        {
          type: "hlines",
          items: shape.guides.map((y) => ({
            y,
            color: GUIDE,
            dash: y === 50 || y === 0 || y === 0.5 ? undefined : [2, 4],
          })),
        } as Layer,
        { type: "line", t, y, color, width: 1.4, gap },
      ],
      legend: (i) =>
        i === null
          ? []
          : [
              {
                label: unitName(unit),
                value: shape.show(y[i]),
                color,
              },
            ],
    });
  };
  // A sign or a flag reads best as a strip row beside the others; the rest are lines.
  const strip = (name: string) =>
    ["sign", "flag"].includes(displays.get(name) ?? "");
  for (const name of settings.columns)
    if (!strip(name))
      line(`in:${name}`, name, name, units.get(name) ?? "", LINE);
  // Outcomes are known only after the decision, so they wear the warning colour.
  for (const name of settings.labels)
    line(
      `out:${name}`,
      `Outcome · ${name}`,
      name,
      outcomes.get(name) ?? "",
      WARN,
    );

  // Study panes: out-of-sample bracket forecast, volatility forecast, and ledger equity.
  if (
    bracketTrace &&
    !bracketTrace.stale &&
    settings.study.bracketForecast &&
    bracketTrace.forecast_series &&
    bracketTrace.forecast_series.t.length
  ) {
    const fs = bracketTrace.forecast_series;
    const h = bracketTrace.options?.horizon ?? 60;
    panes.push({
      id: "study:bracket",
      title: `Bracket forecast · ${h}m (OOS)`,
      weight: 1.1,
      layers: [
        { type: "hlines", items: [{ y: 0, color: GUIDE }] },
        {
          type: "line",
          t: fs.t,
          y: fs.actual,
          color: WARN + "cc",
          width: 1.2,
          gap: Infinity,
        },
        {
          type: "line",
          t: fs.t,
          y: fs.forecast,
          color: LINE,
          width: 1.5,
          gap: Infinity,
        },
        {
          type: "line",
          t: fs.t,
          y: fs.cost,
          color: "#e8eef1aa",
          width: 1.1,
          dash: [4, 3],
          gap: Infinity,
        },
      ],
      legend: (index, cursorT) => {
        if (index === null) return [];
        const atT = cursorT ?? t[index];
        const k = nearestAt(fs.t, atT);
        if (k < 0) return [];
        const items: LegendItem[] = [];
        if (fs.t[k] !== atT)
          items.push({
            label: input.format(fs.t[k], step >= 86400 ? "date" : "full"),
          });
        items.push(
          { label: "forecast", value: signed(fs.forecast[k]), color: LINE },
          { label: "cost", value: fixed(fs.cost[k]), color: "#e8eef1" },
          { label: "realized", value: signed(fs.actual[k]), color: WARN },
          { label: fs.take[k] ? "traded" : "declined" },
        );
        return items;
      },
    });
  }

  if (
    volTrace &&
    !volTrace.stale &&
    settings.study.volForecast &&
    volTrace.series &&
    volTrace.series.t.length
  ) {
    const vs = volTrace.series;
    const h = volTrace.horizon ?? 60;
    panes.push({
      id: "study:volatility",
      title: `Volatility forecast · ${h}m (OOS)`,
      weight: 1.1,
      layers: [
        { type: "hlines", items: [{ y: 0, color: GUIDE }] },
        {
          type: "line",
          t: vs.t,
          y: vs.actual,
          color: WARN + "cc",
          width: 1.2,
          gap: Infinity,
        },
        {
          type: "line",
          t: vs.t,
          y: vs.clock,
          color: "#93a1aaaa",
          width: 1.1,
          dash: [4, 3],
          gap: Infinity,
        },
        {
          type: "line",
          t: vs.t,
          y: vs.forecast,
          color: LINE,
          width: 1.5,
          gap: Infinity,
        },
      ],
      legend: (index, cursorT) => {
        if (index === null) return [];
        const atT = cursorT ?? t[index];
        const k = nearestAt(vs.t, atT);
        if (k < 0) return [];
        const items: LegendItem[] = [];
        if (vs.t[k] !== atT)
          items.push({
            label: input.format(vs.t[k], step >= 86400 ? "date" : "full"),
          });
        items.push(
          { label: "model", value: signed(vs.forecast[k]), color: LINE },
          { label: "clock", value: signed(vs.clock[k]), color: "#93a1aa" },
          { label: "realized", value: signed(vs.actual[k]), color: WARN },
        );
        return items;
      },
    });
  }

  if (
    bracketTrace &&
    !bracketTrace.stale &&
    settings.study.equity &&
    bracketTrace.equity &&
    bracketTrace.equity.t.length
  ) {
    const eq = bracketTrace.equity;
    const steps = { t: [] as number[], y: [] as number[] };
    let prev = 0;
    for (let i = 0; i < eq.t.length; i++) {
      const next = eq.cum_usd[i] ?? prev;
      steps.t.push(eq.t[i], eq.t[i]);
      steps.y.push(prev, next);
      prev = next;
    }
    const color = eq.net_usd >= 0 ? UP : DOWN;
    panes.push({
      id: "study:equity",
      title: `Ledger equity · 1 pos (${bracketTrace.options?.horizon ?? 60}m)`,
      weight: 1.0,
      format: (v) => (v < 0 ? "−$" : "$") + compact(Math.abs(v)),
      layers: [
        { type: "hlines", items: [{ y: 0, color: GUIDE }] },
        { type: "line", t: steps.t, y: steps.y, color, width: 1.5 },
      ],
      legend: (index, cursorT) => {
        if (index === null) return [];
        const atT = cursorT ?? t[index];
        const k = upperBound(eq.t, atT) - 1;
        const cum = k < 0 ? 0 : (eq.cum_usd[k] ?? 0);
        return [
          { label: "closed", value: String(k + 1) },
          {
            label: "cumulative",
            value:
              (cum < 0 ? "−$" : "$") +
              Math.abs(Math.round(cum)).toLocaleString(),
            color,
          },
        ];
      },
    });
  }

  const rows = timeline.ladders.flatMap((ladder) =>
    settings.ladders[ladder.id]
      ? ladder.rungs.flatMap((rung) => {
          const values = data.ladders[ladder.id]?.[rung];
          return values
            ? [
                {
                  label: `${SHORT[ladder.id] ?? ladder.id} ${rung}`,
                  color: (i: number) => {
                    const v = values[i];
                    return v == null ? null : v > 0 ? UP : v < 0 ? DOWN : FLAT;
                  },
                },
              ]
            : [];
        })
      : [],
  );
  const shares = data.match;
  type Row = { label: string; color: (i: number) => string | null };
  const matched: Row[] = shares
    ? [
        {
          label: "condition",
          color: (i: number) => {
            const v = shares[i];
            return v == null ? null : v > 0 ? MATCH : FLAT;
          },
        },
      ]
    : [];
  const signals = matched.concat(
    settings.columns.filter(strip).flatMap((name) => {
      const values = data.columns[name];
      if (!values) return [];
      const flag = displays.get(name) === "flag";
      return [
        {
          label: name,
          color: (i: number) => {
            const v = values[i];
            if (v == null) return null;
            if (flag) return v > 0 ? SERIOUS : FLAT;
            return v > 0 ? UP : v < 0 ? DOWN : FLAT;
          },
        },
      ];
    }),
  );
  if (signals.length)
    panes.push({
      id: "signals",
      title: "Signals",
      height: signals.length * 12 + 2,
      layers: [
        {
          type: "strips",
          t,
          starts: data.match_start,
          step,
          rows: signals,
        },
      ],
    });
  if (rows.length)
    panes.push({
      id: "ladders",
      title: "Timeframes",
      height: rows.length * 12 + 2,
      layers: [{ type: "strips", t, step, rows }],
    });

  const vlines: VLine[] = [];
  const spans = input.axis.spans.filter(
    (s) => s.start >= data.start && s.start <= data.end,
  );
  if (settings.sessions && spans.length <= 45)
    for (const span of spans) vlines.push({ t: span.start, color: "#33414b" });
  const opens = new Map(
    timeline.sessions.map((s) => [s.day, s.segments[0][0]]),
  );
  const rolls = timeline.rolls.flatMap(([day, front]) => {
    const at = opens.get(day);
    return at !== undefined && at >= data.start && at <= data.end
      ? [{ at, front }]
      : [];
  });
  if (rolls.length <= ROLL_LIMIT)
    for (const { at, front } of rolls)
      vlines.push({
        t: at,
        color: "#c9d4da",
        dash: [6, 3],
        label: `roll → ${front}`,
        priority: 2,
      });
  else notes.push(`${rolls.length} rolls are hidden at this range.`);
  if (events && settings.events) {
    for (const event of events.events) {
      const category = events.types[event[1]]?.category ?? "";
      if (["venue_session", "pit_session", "fix"].includes(category)) continue;
      vlines.push({
        t: event[0],
        color:
          (EVENT_COLORS[category] ?? "#5d6b76") +
          (event[2] === "scheduled" ? "" : "aa"),
        dash: [2, 3],
        label: title(event[1]),
        priority: 1,
      });
    }
    const hidden = Object.keys(events.omitted).length;
    if (hidden)
      notes.push(
        `${hidden} frequent event types are hidden at this range. Zoom in to see them.`,
      );
  }
  vlines.sort((a, b) => a.t - b.t);
  const bands =
    shares && data.match_start
      ? matchBands(t, data.match_start, step, shares)
      : [];
  if (shares && data.condition)
    notes.push(
      `Shaded where ${data.condition} held: darker where more minutes held.`,
    );
  return {
    content: {
      panes,
      vlines,
      bands,
      snap: t,
      snapStarts: data.match_start,
      snapStep: step,
    },
    notes,
  };
}

/** Shade the buckets where a condition held, in three strengths by the share of minutes
 * it held in, joining neighbouring buckets of the same strength. A band runs from the
 * start of a bucket's first minute to the end of its last, so a bucket shorter than its
 * step, or a clearing date of several segments, is shaded exactly. */
function matchBands(
  t: number[],
  starts: number[],
  step: number,
  shares: ArrayLike<number | null>,
): Band[] {
  const bands: Band[] = [];
  let current: Band | null = null;
  let held = 0;
  for (let i = 0; i < t.length; i++) {
    const v = shares[i] ?? 0;
    const level = v <= 0 ? 0 : v < 1 / 3 ? 1 : v < 2 / 3 ? 2 : 3;
    const joined = i > 0 && starts[i] - t[i - 1] <= step * 0.5;
    if (current && level === held && joined) {
      current.t1 = t[i];
      continue;
    }
    current = null;
    held = level;
    if (level)
      bands.push(
        (current = {
          t0: starts[i],
          t1: t[i],
          color: MATCH + ["", "2a", "45", "66"][level],
        }),
      );
  }
  return bands;
}

/** Confirmed price pivots of one frame: a triangle at the extreme close, a dashed line to
 * the minute whose close confirmed it, and a hollow circle there. */
function pivotLayers(
  pivots: PanelPivots | null,
  frame: number,
  notes: string[],
): Layer[] {
  if (!frame || !pivots || pivots.frame !== frame) return [];
  if (!pivots.pivots) {
    notes.push(
      `${frameName(frame)} pivots hidden: too many to draw (${pivots.count.toLocaleString()}). Zoom in.`,
    );
    return [];
  }
  const labelled = pivots.pivots.length <= PIVOT_LABELS;
  const lags: Segment[] = [];
  const confirmations: Marker[] = [];
  const marks: Marker[] = [];
  for (const pivot of pivots.pivots) {
    const [confirmed, extreme, side, price] = pivot;
    lags.push({
      t0: extreme,
      y0: price,
      t1: confirmed,
      y1: price,
      color: PIVOT + "99",
      dash: [2, 2],
    });
    confirmations.push({
      t: confirmed,
      y: price,
      shape: "circle",
      size: 2,
      color: PIVOT,
      hollow: true,
    });
    marks.push({
      t: extreme,
      y: price,
      shape: side > 0 ? "down" : "up",
      color: PIVOT,
      size: 4.5,
      text: labelled ? classText(pivot) : undefined,
    });
  }
  return [
    { type: "segments", items: lags },
    { type: "markers", items: confirmations },
    { type: "markers", items: marks },
  ];
}

function classText([, , side, , cls]: PanelPivot) {
  if (cls === 2) return "";
  if (cls === 0) return side > 0 ? "EH" : "EL";
  return (cls > 0 ? "H" : "L") + (side > 0 ? "H" : "L");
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

function nearestAt(seriesT: number[], target: number): number {
  if (!seriesT.length) return -1;
  const k = upperBound(seriesT, target) - 1;
  return k >= 0 ? k : -1;
}

/** Rule decisions and policy trades from a bracket study trace: both accepted and
 * declined decision triangles sit at the decision close `(d.t, decision_price)` with
 * hollow vs solid encoding `take`. Accepted trades anchor their stop/target boxes and
 * entry-to-exit path at the modeled entry `(entry_t, entry_price)`, adding a hollow
 * entry diamond when entry shifts in time or price from the decision close. */
export function studyDecisionLayers(
  trace: BracketTrace | null,
  study: StudySettings,
  notes: string[],
  visibleRange: [number, number] | null,
): Layer[] {
  if (!trace || trace.stale || !study.decisions) return [];
  if (trace.decisions === null) {
    notes.push(
      `${(trace.count ?? 0).toLocaleString()} rule decisions in range. Zoom in to draw them on price.`,
    );
    return [];
  }
  const d = trace.decisions;
  if (!d || !d.t.length) return [];
  // Count visible accepted trades (not the wider padded fetch) for the 160-trade box cap.
  let takenCount = 0;
  for (let i = 0; i < d.take.length; i++) {
    if (!d.take[i]) continue;
    if (
      visibleRange &&
      (d.exit_t[i] < visibleRange[0] ||
        Math.min(d.t[i], d.entry_t[i]) > visibleRange[1])
    )
      continue;
    takenCount++;
  }
  const detailed = takenCount <= 160;
  const boxes: Box[] = [];
  const paths: Segment[] = [];
  const marks: Marker[] = [];
  for (let i = 0; i < d.t.length; i++) {
    const side = d.side[i];
    const shape = side > 0 ? "up" : "down";
    const decisionPx = d.decision_price[i];
    if (!d.take[i]) {
      if (decisionPx != null)
        marks.push({
          t: d.t[i],
          y: decisionPx,
          shape,
          color: "#93a1aa",
          size: detailed ? 4.5 : 3,
          hollow: true,
        });
      continue;
    }
    const entry = d.entry_price[i];
    const exit = d.exit_price[i];
    if (entry == null || exit == null) continue;
    const won = (d.net[i] ?? 0) > 0;
    const led = Boolean(d.ledger[i]);
    const decisionColor = led ? "#e8eef1" : "#7db7f5";
    if (decisionPx != null)
      marks.push({
        t: d.t[i],
        y: decisionPx,
        shape,
        color: decisionColor,
        size: detailed ? (led ? 5.5 : 4.5) : 3,
      });
    if (detailed && study.brackets) {
      const stop = d.stop_price[i];
      const target = d.target_price[i];
      if (target != null)
        boxes.push({
          t0: d.entry_t[i],
          t1: d.exit_t[i],
          y0: entry,
          y1: target,
          color: UP + (led ? "24" : "14"),
        });
      if (stop != null)
        boxes.push({
          t0: d.entry_t[i],
          t1: d.exit_t[i],
          y0: entry,
          y1: stop,
          color: DOWN + (led ? "24" : "14"),
        });
    }
    paths.push({
      t0: d.entry_t[i],
      y0: entry,
      t1: d.exit_t[i],
      y1: exit,
      color: (won ? UP : DOWN) + (led ? "" : "88"),
      width: led ? 1.8 : 1.1,
    });
    if (
      detailed &&
      (d.entry_t[i] !== d.t[i] ||
        (decisionPx != null && Math.abs(entry - decisionPx) > 1e-9))
    )
      marks.push({
        t: d.entry_t[i],
        y: entry,
        shape: "diamond",
        color: decisionColor,
        size: 2.5,
        hollow: true,
      });
    marks.push({
      t: d.exit_t[i],
      y: exit,
      shape: "cross",
      color: won ? UP : DOWN,
      size: detailed ? 4 : 2.5,
    });
  }
  const layers: Layer[] = [];
  if (boxes.length) layers.push({ type: "boxes", items: boxes });
  if (paths.length) layers.push({ type: "segments", items: paths });
  if (marks.length) layers.push({ type: "markers", items: marks });
  return layers;
}
