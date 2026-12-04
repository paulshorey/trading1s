import type {
  Content,
  Layer,
  LegendItem,
  Pane,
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
import { DOWN, EVENT_COLORS, FLAT, UP, WARN } from "@/signals/panes";
import type { PanelTimeline, PanelWindow } from "@/panel/data";
import { unitName } from "@/units";

export type PanelSettings = {
  zone: string;
  resolution: number | "auto";
  volume: boolean;
  columns: string[];
  /** Outcomes measured after the decision. Drawn apart from the inputs. */
  labels: string[];
  ladders: Record<string, boolean>;
  events: boolean;
  sessions: boolean;
};

export const PANEL_DEFAULTS: PanelSettings = {
  zone: "America/Chicago",
  resolution: "auto",
  volume: true,
  columns: ["rsi_15", "mom_60"],
  labels: [],
  ladders: { momentum: true, rsi: true, range: false, structure: true },
  events: true,
  sessions: true,
};

const LINE = "#338ced";
const GUIDE = "#3b4852";
/** More roll markers than this in the loaded range would bury the chart. */
const ROLL_LIMIT = 16;

const SHORT: Record<string, string> = {
  momentum: "mom",
  rsi: "RSI",
  range: "range",
  structure: "steps",
};

/** How a column is drawn, from its unit and name. */
function form(name: string, unit: string) {
  if (unit === "index_0_100")
    return {
      range: [0, 100] as [number, number],
      guides: [30, 50, 70],
      show: fixed,
    };
  if (unit === "seconds")
    return { guides: [], show: (v: number | null | undefined) => duration(v) };
  if (name.startsWith("range_pos"))
    return { range: [0, 1] as [number, number], guides: [0.5], show: fixed };
  if (name.startsWith("activity_")) return { guides: [], show: fixed };
  if (unit === "flag")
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
  events: EventsData | null;
  inset: number;
  format(t: number, kind: "full" | "date"): string;
}): { content: Content; notes: string[] } {
  const { timeline, data, settings, events } = input;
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
          up: UP,
          down: DOWN,
        },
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
    const y = id.startsWith("out:") ? data.labels[name] : data.columns[name];
    if (!y) return;
    const shape = form(name, unit);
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
  for (const name of settings.columns)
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
      });
    }
    const hidden = Object.keys(events.omitted).length;
    if (hidden)
      notes.push(
        `${hidden} frequent event types are hidden at this range. Zoom in to see them.`,
      );
  }
  vlines.sort((a, b) => a.t - b.t);
  return { content: { panes, vlines, snap: t, snapStep: step }, notes };
}
