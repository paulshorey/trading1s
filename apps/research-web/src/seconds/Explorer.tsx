import type { ReactNode } from "react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  TimeChart,
  TradingAxis,
  type Content,
  type Layer,
  type TimeChartHandle,
  type View,
} from "@lib/research-charts";
import { api } from "@/api";
import { PageLayout } from "@/PageLayout";
import { timeFormatter } from "@/signals/format";
import "@/seconds/seconds.css";

type Pins = Record<string, string>;
type Feature = { description: string; readiness: string; unit: string };
type Session = {
  day: string;
  symbol: string | null;
  previous: string | null;
  pending: string | null;
  status: string;
  segments: [number, number][];
};
type Timeline = {
  pins: Pins;
  features: Record<string, Feature>;
  sessions: Session[];
};
type SessionWarmup = {
  available: number;
  required: number;
  history_from: string | null;
  earliest: string | null;
};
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
function warmupDetail(progress: SessionWarmup | undefined) {
  if (!progress) return "";
  const count = `${progress.available} of ${progress.required} prior sessions`;
  const earliest =
    progress.available < progress.required && progress.earliest
      ? ` · sufficient history possible ${progress.earliest} with continuous coverage`
      : "";
  return ` · ${count}${earliest}`;
}
function useData<T>(url: string | null) {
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
    vlines: sessions
      .filter((s) => s.status === "post_roll" || s.status === "pre_roll")
      .map((s) => ({
        t: s.segments[0][0],
        color: "#ffbd65",
        label:
          s.status === "post_roll"
            ? `ROLL · ${s.previous ?? "—"} → ${s.symbol ?? "—"}`
            : "PRE-ROLL · EXCLUDED",
      })),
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
function Workspace({
  timeline,
  product,
  inventory,
  navigation,
}: {
  timeline: Timeline;
  product: string;
  inventory: boolean;
  navigation: ReactNode;
}) {
  const chart = useRef<TimeChartHandle>(null);
  const [hash] = useState(() => new URLSearchParams(location.hash.slice(1)));
  const sessions = timeline.sessions;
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
      return { u0: axis.toU(t), u1: axis.toU(end) };
    const session =
      sessions.find((s) => s.status === "post_roll") ??
      sessions.find((s) => s.status === "active") ??
      sessions[0];
    const mid = axis.toU(session.segments[0][0]);
    return { u0: Math.max(0, mid - 450), u1: Math.min(axis.total, mid + 450) };
  }, [sessions, axis, hash]);
  const [view, setView] = useState<View>(initial);
  const [selected, setSelected] = useState(() => [
    ...new Set(
      (hash.get("c") ?? "rsi_15,mom_60")
        .split(",")
        .filter((k) => k in timeline.features),
    ),
  ]);
  const [filter, setFilter] = useState("");
  const [readinessDay, setReadinessDay] = useState(() => {
    const center = axis.toT((initial.u0 + initial.u1) / 2);
    return (
      sessions.find((s) =>
        s.segments.some(([a, b]) => a <= center && center <= b),
      ) ?? sessions[0]
    ).day;
  });
  const priorSessions = useData<Record<string, SessionWarmup>>(
    inventory
      ? "seconds/warmup?" +
          new URLSearchParams({
            product,
            day: readinessDay,
            pins: JSON.stringify(timeline.pins),
          })
      : null,
  );
  const [cursor, setCursor] = useState<number | null>(null);
  const [candle, setCandle] = useState(hash.get("candle") ?? "1m");
  const [manual, setManual] = useState(0);
  const minStep = (view.u1 - view.u0) / 4500;
  const step =
    levels.find(
      (v) => v >= Math.max(minStep, manual || (view.u1 - view.u0) / 1200),
    ) ?? 86400;
  const start = Math.floor(axis.toT(view.u0)),
    end = Math.ceil(axis.toT(Math.max(view.u0, view.u1 - 1)) + 1);
  const params = new URLSearchParams({
    product,
    start: String(start),
    end: String(end),
    step: String(step),
    candle,
    columns: selected.join(","),
    pins: JSON.stringify(timeline.pins),
  });
  const result = useData<{ blocks: Block[] }>(
    inventory ? null : "seconds/window?" + params,
  );
  const blocks = useMemo(() => result?.data?.blocks ?? [], [result]);
  const model = useMemo(
    () => content(blocks, selected, step, sessions),
    [blocks, selected, step, sessions],
  );
  useLayoutEffect(() => {
    chart.current?.setView(initial);
    if (chart.current) setView(chart.current.getView());
  }, [initial]);
  useEffect(() => {
    history.replaceState(
      null,
      "",
      "#" +
        new URLSearchParams({
          p: product,
          a: String(start),
          b: String(end),
          c: selected.join(","),
          candle,
          pins: JSON.stringify(timeline.pins),
        }),
    );
  }, [start, end, product, selected, candle, timeline.pins]);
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
  const items = Object.entries(timeline.features).filter(([k, v]) =>
    (k + " " + v.description).toLowerCase().includes(filter.toLowerCase()),
  );
  function move(day: string) {
    const session = sessions.find((s) => s.day === day);
    if (!session) return;
    const u0 = axis.toU(session.segments[0][0]);
    const next = {
      u0,
      u1: Math.min(
        axis.total,
        u0 + Math.min(3600, session.segments[0][1] - session.segments[0][0]),
      ),
    };
    if (inventory) {
      setReadinessDay(day);
      setView(next);
    } else chart.current?.setView(next, true);
  }
  if (inventory)
    return (
      <PageLayout navigation={navigation} className="inventory-main">
        <div className="catalog">
          <h1>Training inputs</h1>
          <label>
            History at session open{" "}
            <select value={readinessDay} onChange={(e) => move(e.target.value)}>
              {sessions.map((s) => (
                <option key={s.day} value={s.day}>
                  {s.day} · {s.symbol ?? "No selected delivery"}
                </option>
              ))}
            </select>
          </label>
          {priorSessions?.error && <p role="alert">{priorSessions.error}</p>}
          <input
            aria-label="Filter inventory"
            placeholder="Find an input"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
          <div className="catalog-table">
            <table>
              <thead>
                <tr>
                  <th>Input</th>
                  <th>Definition</th>
                  <th>Ready when</th>
                  <th>Unit</th>
                </tr>
              </thead>
              <tbody>
                {items.map(([name, f]) => (
                  <tr key={name}>
                    <td>
                      <a
                        href={
                          "/signals/#" +
                          new URLSearchParams({
                            p: product,
                            c: name,
                            pins: JSON.stringify(timeline.pins),
                            a: String(start),
                            b: String(end),
                          })
                        }
                      >
                        {name}
                      </a>
                    </td>
                    <td>{f.description}</td>
                    <td>
                      {f.readiness}
                      {warmupDetail(priorSessions?.data?.[name])}
                      {priorSessions?.data?.[name]?.history_from && (
                        <div>
                          For a fresh build, include history from{" "}
                          {priorSessions.data[name].history_from}.
                        </div>
                      )}
                    </td>
                    <td>{f.unit}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </PageLayout>
    );
  const inputOptions = (
    <div className="input-picker" role="group" aria-label="Chart inputs">
      <label htmlFor="filter-chart-inputs">Inputs ({selected.length})</label>
      <input
        id="filter-chart-inputs"
        type="search"
        aria-label="Filter inputs"
        placeholder="Find an input"
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
      />
      <div className="input-checks">
        {[...items]
          .sort(
            ([a], [b]) =>
              Number(selected.includes(b)) - Number(selected.includes(a)),
          )
          .map(([key, feature]) => (
            <label key={key} title={feature.description}>
              <input
                type="checkbox"
                checked={selected.includes(key)}
                disabled={!selected.includes(key) && selected.length >= 24}
                onChange={() => toggle(key)}
              />
              <span>{key}</span>
            </label>
          ))}
      </div>
    </div>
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
          {selected.map((k) => (
            <span key={k}>
              {k}{" "}
              {point.b.columns[k][point.i]?.toFixed(4) ??
                "— " + inputRequirement(k, timeline)}
              {warmupDetail(point.b.session_warmup?.[k])}
            </span>
          ))}
        </>
      ) : (
        "Hover over a candle to inspect its delivery, eligibility and input values."
      )}
    </div>
  );
  return (
    <PageLayout
      navigation={navigation}
      className="explorer"
      options={inputOptions}
      readout={readout}
    >
      {blocks.some(
        (b) => b.status === "post_roll" || b.status === "pre_roll",
      ) && (
        <div className="roll-notice" role="status">
          {Array.from(
            new Set(
              blocks
                .filter((b) => b.status.includes("roll"))
                .map((b) =>
                  b.status === "post_roll"
                    ? `Contract roll · ${b.previous ?? "—"} → ${b.symbol ?? "—"} · Incoming session excluded`
                    : `Pre-roll exclusion · ${b.symbol ?? "Awaiting eligible delivery"}`,
                ),
            ),
          ).join(" / ")}
        </div>
      )}
      <section className="controls">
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
        <button
          onClick={() => {
            const mid = (view.u0 + view.u1) / 2;
            chart.current?.setView({ u0: mid - 60, u1: mid + 60 }, true);
          }}
        >
          Inspect seconds
        </button>
        <small>
          {result?.error ?? (!result ? "Loading…" : step + "s buckets · UTC")}
        </small>
      </section>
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
    </PageLayout>
  );
}
function App() {
  const [hash] = useState(() => new URLSearchParams(location.hash.slice(1)));
  const catalog = useData<{ products: string[]; pins: Pins }>(
    "seconds/catalog",
  );
  const products = catalog?.data?.products ?? [];
  const [choice, choose] = useState(hash.get("p") ?? "GC");
  const product = products.includes(choice) ? choice : products[0];
  const data = useData<Timeline>(
    product
      ? "seconds/timeline?" +
          new URLSearchParams({
            product,
            pins:
              product === hash.get("p") && hash.has("pins")
                ? hash.get("pins")!
                : JSON.stringify(catalog!.data!.pins),
          })
      : null,
  );
  const inventory = location.pathname.startsWith("/inventory");
  const navigation = (
    <>
      <a className="site-brand" href="/">
        Trading1s
      </a>
      <a
        href={"/signals/" + location.hash}
        onClick={(e) => (e.currentTarget.hash = location.hash)}
        aria-current={!inventory ? "page" : undefined}
      >
        Explorer
      </a>
      <a
        href={"/inventory/" + location.hash}
        onClick={(e) => (e.currentTarget.hash = location.hash)}
        aria-current={inventory ? "page" : undefined}
      >
        Inventory
      </a>
      <select
        aria-label="Product"
        value={product ?? ""}
        onChange={(e) => choose(e.target.value)}
      >
        {products.map((p) => (
          <option key={p}>{p}</option>
        ))}
      </select>
    </>
  );
  if (data?.data)
    return (
      <Workspace
        key={product}
        timeline={data.data}
        product={product}
        inventory={inventory}
        navigation={navigation}
      />
    );
  return (
    <PageLayout navigation={navigation}>
      <p className="workspace-message" role="status">
        {catalog?.error ??
          data?.error ??
          (catalog?.data && !products.length
            ? "No published one-second datasets. Build one with research seconds."
            : "Loading decision data…")}
      </p>
    </PageLayout>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
