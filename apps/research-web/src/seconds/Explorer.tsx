import type { ReactNode } from "react";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  TimeChart,
  type Content,
  type Layer,
  type TimeChartHandle,
  type View,
} from "@lib/research-charts";
import { ChartInputs } from "@/seconds/ChartInputs";
import { ChartLayout } from "@/ChartLayout";
import { timeFormatter } from "@/signals/format";
import {
  sessionOpenView,
  useData,
  useLocation,
  useTimelineView,
  viewBounds,
  warmupDetail,
  type Session,
  type SessionWarmup,
  type Timeline,
} from "@/seconds/data";

type Block = {
  session_warmup: Record<string, SessionWarmup>;
  day: string;
  symbol: string | null;
  previous: string | null;
  status: string;
  reason: string | null;
  start: number[];
  t: number[];
  ohlc: (number | null)[][];
  columns: Record<string, (number | null)[]>;
  eligible: boolean[];
  coverage: boolean[];
};
const format = timeFormatter("UTC");
const levels = [1, 5, 15, 30, 60, 300, 900, 3600, 14400, 86400];
const statusName: Record<string, string> = {
  active: "Active",
  pre_roll: "Pre-roll exclusion",
  post_roll: "Post-roll exclusion",
  abstain: "No eligible delivery",
};
const abstentionReason: Record<string, string> = {
  no_prior_session: "Prior clearing session unavailable",
  unverified_trade_date: "Trade date unverified",
  incomplete_prior_coverage: "Prior clearing session coverage incomplete",
  incomplete_prior_mapping: "Prior delivery mappings incomplete",
  no_eligible_prior_volume:
    "Prior session has no eligible delivery with volume",
};
function decisionStatus(block: Block, index: number) {
  if (block.status === "pre_roll") return "Outgoing clearing session excluded";
  if (block.status === "post_roll") return "Incoming clearing session excluded";
  if (block.status === "abstain") {
    const detail = block.reason && abstentionReason[block.reason];
    return detail ? `No eligible delivery · ${detail}` : "No eligible delivery";
  }
  if (!block.coverage[index]) return "Coverage unavailable for this second";
  return block.eligible[index]
    ? "Decision eligible"
    : "Selected inputs unavailable";
}
function inputRequirement(name: string, timeline: Timeline) {
  const peer = /^peer_([^_]+)_/.exec(name)?.[1];
  if (!peer) return timeline.features[name].readiness;
  return timeline.pins[peer]
    ? `Pinned ${peer} dataset · ${timeline.features[name].readiness}`
    : `${peer} dataset pin missing`;
}
function content(
  blocks: Block[],
  names: string[],
  step: number,
  sessions: Session[],
): Content {
  const snap = blocks.flatMap((b) => b.t);
  const prices: Layer[] = blocks.map((b) => ({
    type: "candles",
    t: b.t,
    o: b.ohlc.map((v) => v[0]),
    h: b.ohlc.map((v) => v[1]),
    l: b.ohlc.map((v) => v[2]),
    c: b.ohlc.map((v) => v[3]),
    step,
    up: "#70ceb1",
    down: "#f28972",
  }));
  return {
    snap,
    snapStarts: blocks.flatMap((b) => b.start),
    snapStep: step,
    bands: sessions
      .filter((s) => s.status !== "active")
      .flatMap((s) =>
        s.segments.map(([t0, t1]) => ({
          t0,
          t1,
          color: s.status === "abstain" ? "#878f991c" : "#ffae3825",
        })),
      ),
    vlines: sessions.flatMap(
      ({ status, symbol, previous, pending, segments }) => {
        if (status !== "pre_roll" && status !== "post_roll") return [];
        const before = status === "pre_roll" ? (symbol ?? previous) : previous;
        const after = status === "pre_roll" ? pending : symbol;
        return [
          {
            t: segments[0][0],
            color: "#ffbd65",
            label: before && after ? `Roll ${before} → ${after}` : undefined,
          },
        ];
      },
    ),
    panes: [
      { id: "price", title: "Price", weight: 3, layers: prices },
      ...names.map((name, i) => ({
        id: name,
        title: name,
        weight: 1,
        layers: blocks.map(
          (b): Layer => ({
            type: "line",
            t: b.t,
            y: b.columns[name],
            color: ["#a1c7ff", "#edb569", "#a4d7b8"][i % 3],
            gap: step * 2,
          }),
        ),
      })),
    ],
  };
}
export function Explorer({
  timeline,
  product,
  productPicker,
  navigation,
}: {
  timeline: Timeline;
  product: string;
  productPicker: ReactNode;
  navigation: ReactNode;
}) {
  const chart = useRef<TimeChartHandle>(null);
  const sessions = timeline.sessions;
  const { axis, hash, initial } = useTimelineView(sessions);
  const [view, setView] = useState<View>(initial);
  const [selected, setSelected] = useState(() => [
    ...new Set(
      (hash.get("c") ?? "rsi_15,mom_60")
        .split(",")
        .filter((k) => k in timeline.features),
    ),
  ]);
  const [cursor, setCursor] = useState<number | null>(null);
  const [candle, setCandle] = useState(hash.get("candle") ?? "1m");
  const [manual, setManual] = useState(0);
  const minStep = (view.u1 - view.u0) / 4500;
  const step =
    levels.find(
      (v) => v >= Math.max(minStep, manual || (view.u1 - view.u0) / 1200),
    ) ?? 86400;
  const { start, end } = viewBounds(axis, view);
  const params = new URLSearchParams({
    product,
    start: String(start),
    end: String(end),
    step: String(step),
    candle,
    columns: [...selected].sort().join(","),
    pins: JSON.stringify(timeline.pins),
  });
  const result = useData<{ blocks: Block[] }>("seconds/window?" + params);
  const blocks = useMemo(() => result?.data?.blocks ?? [], [result]);
  const model = useMemo(
    () => content(blocks, selected, step, sessions),
    [blocks, selected, step, sessions],
  );
  useLayoutEffect(() => {
    chart.current?.setView(initial);
    if (chart.current) setView(chart.current.getView());
  }, [initial]);
  useLocation({ product, start, end, selected, candle, pins: timeline.pins });
  const lookup = useMemo(
    () => blocks.flatMap((b) => b.t.map((_, i) => ({ b, i }))),
    [blocks],
  );
  const point = cursor === null ? undefined : lookup[cursor];
  const toggle = (name: string) =>
    setSelected((s) =>
      s.includes(name)
        ? s.filter((k) => k !== name)
        : s.length < 24
          ? [...s, name]
          : s,
    );
  function move(day: string) {
    const session = sessions.find((s) => s.day === day);
    if (session) chart.current?.setView(sessionOpenView(axis, session), true);
  }
  const inputOptions = (
    <ChartInputs
      features={timeline.features}
      selected={selected}
      onToggle={toggle}
      onReorder={setSelected}
    />
  );
  const readout = (
    <div className="decision-readout">
      {point ? (
        <>
          <strong>
            {format(point.b.t[point.i], "full")} ·{" "}
            {point.b.symbol ?? "No contract"}
          </strong>
          <span>{decisionStatus(point.b, point.i)}</span>
          {selected.map((k) => {
            const value = point.b.columns[k][point.i]?.toFixed(4);
            const unavailable = value === undefined;
            const detail = warmupDetail(point.b.session_warmup?.[k]);
            return (
              <div className="decision-input" key={k}>
                <span>{k}</span>
                <span className="decision-value">{value ?? "—"}</span>
                {(unavailable || detail) && (
                  <small>
                    {unavailable ? inputRequirement(k, timeline) : ""}
                    {unavailable ? detail : detail.replace(/^ · /, "")}
                  </small>
                )}
              </div>
            );
          })}
        </>
      ) : (
        "Hover over a candle to inspect its delivery, eligibility and input values."
      )}
    </div>
  );
  return (
    <ChartLayout
      navigation={navigation}
      className="explorer"
      options={inputOptions}
      controls={
        <>
          {productPicker}
          <label>
            Session{" "}
            <select
              aria-label="Jump to session"
              value=""
              onChange={(e) => move(e.target.value)}
            >
              <option value="">{format(start, "date")}</option>
              {sessions.map((s) => (
                <option key={s.day} value={s.day}>
                  {s.day} · {s.symbol ?? "—"} · {statusName[s.status]}
                </option>
              ))}
            </select>
          </label>
          <label>
            Candles{" "}
            <select value={candle} onChange={(e) => setCandle(e.target.value)}>
              <option value="display">Display OHLC</option>
              <option value="1m">Rolling 1m @ 1s</option>
              <option value="1h">Rolling 1h @ 1s</option>
            </select>
          </label>
          <label>
            Display{" "}
            <select
              value={manual}
              onChange={(e) => setManual(Number(e.target.value))}
            >
              <option value={0}>Auto · {step}s</option>
              {levels.map((l) => (
                <option key={l} value={l}>
                  {l}s
                </option>
              ))}
            </select>
          </label>
          <label>
            Rolls{" "}
            <select value="" onChange={(e) => move(e.target.value)}>
              <option value="">Jump to roll</option>
              {sessions
                .filter((s) => s.status === "post_roll")
                .map((s) => (
                  <option key={s.day} value={s.day}>
                    {s.day} · {s.previous} → {s.symbol}
                  </option>
                ))}
            </select>
          </label>
        </>
      }
      readout={readout}
      notice={
        result?.error ? (
          <p role="alert">{result.error}</p>
        ) : !result ? (
          <p role="status">Loading chart…</p>
        ) : null
      }
    >
      <div className="plot">
        <TimeChart
          ref={chart}
          axis={axis}
          content={model}
          minSpan={10}
          formatTime={format}
          onView={(v, settled) => {
            if (settled) setView(v);
          }}
          onCursor={(c) => setCursor(c?.index ?? null)}
          label="One-second decision chart"
        />
      </div>
    </ChartLayout>
  );
}
