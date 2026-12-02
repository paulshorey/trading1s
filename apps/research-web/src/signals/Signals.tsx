import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  SignalPane,
  type SignalPaneData,
  type TimeWindow,
} from "@lib/research-charts";
import { api } from "@/api";
import "@/signals/signals.css";

type Catalog = Record<string, string[]>;
type Session = TimeWindow & { contracts: string[]; front: string | null };
type View = TimeWindow & { resolution: string; panes: SignalPaneData[] };

function useArchive<T>(path: string, delay = 0) {
  const [result, setResult] = useState<{
    path: string;
    data?: T;
    error?: string;
  }>();
  useEffect(() => {
    const controller = new AbortController();
    const timer = setTimeout(() => {
      api<T>("signals/" + path, { signal: controller.signal })
        .then((data) => {
          if (!controller.signal.aborted) setResult({ path, data });
        })
        .catch((e: Error) => {
          if (!controller.signal.aborted)
            setResult((previous) => ({
              path,
              data: previous?.data,
              error: e.message,
            }));
        });
    }, delay);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [path, delay]);
  const pending = result?.path !== path;
  return {
    data: result?.data,
    error: pending ? undefined : result.error,
    pending,
  };
}

function Status({
  error,
  children,
}: {
  error?: string;
  children?: React.ReactNode;
}) {
  return (
    <div className="message" role={error ? "alert" : "status"}>
      {error || children}
    </div>
  );
}

const fullStamp = (time: number) =>
  new Date(time * 1000).toISOString().slice(0, 19).replace("T", " ");
const same = (a: TimeWindow, b: TimeWindow) =>
  a.start === b.start && a.end === b.end;
const colors = ["#79ddc9", "#f9b773", "#aaaff7", "#74bafa"];

function Viewport({
  session,
  query,
  symbol,
}: {
  session: Session;
  query: string;
  symbol: string;
}) {
  const [range, setRange] = useState<TimeWindow>({
    start: session.start,
    end: session.end,
  });
  const [cursor, setCursor] = useState<number | null>(null);
  const span = range.end - range.start;
  const { data, error, pending } = useArchive<View>(
    "window?" +
      query +
      "&" +
      new URLSearchParams({
        symbol,
        start: String(range.start),
        end: String(range.end),
      }),
    90,
  );
  const displayed = data ?? range;
  const visibleCursor =
    cursor !== null && cursor >= displayed.start && cursor < displayed.end
      ? cursor
      : null;
  function bounded(start: number, width: number) {
    const size = Math.min(
      session.end - session.start,
      Math.max(1, Math.round(width)),
    );
    start = Math.max(
      session.start,
      Math.min(Math.round(start), session.end - size),
    );
    return { start, end: start + size };
  }
  function change(start: number, width: number) {
    setRange(bounded(start, width));
    setCursor(null);
  }
  function zoom(factor: number, anchor: number) {
    const fraction =
      (anchor - displayed.start) /
      Math.max(1, displayed.end - displayed.start - 1);
    setRange((current) => {
      const size = current.end - current.start;
      const width = Math.min(
        session.end - session.start,
        Math.max(1, Math.round(size * factor)),
      );
      return bounded(current.start + fraction * (size - width), width);
    });
    setCursor(null);
  }
  return (
    <>
      <section className="workspace">
        <div className="chart-head">
          <div>
            <span className="instrument">{symbol}</span>
            <h2>Signal history</h2>
          </div>
          <div className="range-controls" aria-label="Viewport controls">
            <button
              aria-label="Previous interval"
              disabled={range.start === session.start}
              onClick={() => change(range.start - span, span)}
            >
              ←
            </button>
            {[
              [900, "15 min"],
              [7200, "2 hours"],
              [session.end - session.start, "Session"],
            ].map(([s, label]) => (
              <button
                key={label}
                aria-pressed={span === s}
                onClick={() =>
                  change(range.start + (span - Number(s)) / 2, Number(s))
                }
              >
                {label}
              </button>
            ))}
            <button
              aria-label="Next interval"
              disabled={range.end === session.end}
              onClick={() => change(range.end, span)}
            >
              →
            </button>
          </div>
        </div>
        <div className="window-info">
          <span>
            {fullStamp(displayed.start)} — {fullStamp(displayed.end - 1)} UTC
          </span>
          <strong role="status">
            {data ? data.resolution + " resolution" : "Loading range…"}
            {data && pending && " · Updating range…"}
          </strong>
        </div>
        {data && error && <Status error={error} />}
        {data ? (
          data.panes.map((p) => (
            <SignalPane
              key={`${p.kind}:${p.frame}:${data.start}:${data.end}`}
              pane={p}
              range={displayed}
              cursor={visibleCursor}
              setCursor={setCursor}
              select={(r) => change(r.start, r.end - r.start)}
              zoom={zoom}
              color={
                p.kind === "price"
                  ? colors[0]
                  : p.frame === "1m@1s"
                    ? colors[1]
                    : p.frame === "10m@10s"
                      ? colors[2]
                      : colors[3]
              }
            />
          ))
        ) : (
          <Status error={error}>Loading native observations…</Status>
        )}
        <div className="chart-foot">
          <span>
            Drag across a chart to inspect an interval. Scroll to zoom.
          </span>
          {!same(range, session) && (
            <button
              onClick={() => change(session.start, session.end - session.start)}
            >
              Reset to session
            </button>
          )}
        </div>
      </section>
      <div className="guide">
        <div>
          <h3>Reading the signals</h3>
          <p>
            Price is the last known close in ticks from the session’s first
            observed close. Hover to see its age. RSI uses each timeframe’s
            completed windows.
          </p>
        </div>
        <div>
          <h3>
            <b className="high">▼</b> Pivot high <b className="low">▲</b> Pivot
            low
          </h3>
          <p>
            Markers sit at the confirmation time and extreme level. Hover for
            both timestamps. RSI pivots use the detector’s 60-emission mean.
          </p>
        </div>
        <div>
          <h3>
            <i className="rising" /> Uptrend <i className="falling" /> Downtrend
          </h3>
          <p>
            Top ticks mark higher highs and higher lows. Bottom ticks mark lower
            highs and lower lows. Hover to distinguish mixed structure from
            unknown.
          </p>
        </div>
      </div>
    </>
  );
}

function SessionChart({ query }: { query: string }) {
  const result = useArchive<Session>("session?" + query);
  const [choice, setChoice] = useState("");
  if (!result.data)
    return <Status error={result.error}>Loading session…</Status>;
  const session = result.data;
  const symbol = choice || session.front || session.contracts[0];
  if (!symbol) return <Status>No outright partitions in this session.</Status>;
  return (
    <>
      <div className="contract-row">
        <label>
          Outright{" "}
          <select value={symbol} onChange={(e) => setChoice(e.target.value)}>
            {session.contracts.map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
        </label>
        <span>
          {session.front
            ? symbol === session.front
              ? "Selected front contract"
              : "Session front · " + session.front
            : "No front selected for this session"}
        </span>
      </div>
      <Viewport key={symbol} session={session} query={query} symbol={symbol} />
    </>
  );
}

function Signals() {
  const result = useArchive<Catalog>("catalog");
  const catalog = result.data;
  const [choice, setChoice] = useState("");
  const [date, setDate] = useState("");
  const product =
    choice || (catalog?.GC ? "GC" : Object.keys(catalog || {})[0]);
  const dates = catalog?.[product] || [];
  const day = date || dates.at(-1) || "";
  const query = new URLSearchParams({ product, day }).toString();
  return (
    <div className="app">
      <header>
        <a className="brand" href="/">
          TRADING<span>1S</span>
        </a>
        <nav>
          <a href="/">Data catalog</a>
          <a href="/signals/" aria-current="page">
            Signal explorer
          </a>
        </nav>
      </header>
      <main>
        <div className="intro">
          <div>
            <h1>Signal explorer</h1>
            <p>
              Inspect historical price, RSI and confirmed structure across
              timeframes.
            </p>
          </div>
          {day && (
            <div className="filters">
              <label>
                Product
                <select
                  value={product}
                  onChange={(e) => {
                    setChoice(e.target.value);
                    setDate("");
                  }}
                >
                  {Object.keys(catalog!)
                    .sort()
                    .map((p) => (
                      <option key={p}>{p}</option>
                    ))}
                </select>
              </label>
              <label>
                Trade date
                <select value={day} onChange={(e) => setDate(e.target.value)}>
                  {[...dates].reverse().map((d) => (
                    <option key={d}>{d}</option>
                  ))}
                </select>
              </label>
            </div>
          )}
        </div>
        {day ? (
          <SessionChart key={query} query={query} />
        ) : (
          <Status error={result.error}>
            {catalog
              ? "No sealed delivery feature sessions found. Publish a feature-view edition to open a chart."
              : "Loading the historical catalog…"}
          </Status>
        )}
      </main>
    </div>
  );
}

createRoot(document.getElementById("root")!).render(<Signals />);
