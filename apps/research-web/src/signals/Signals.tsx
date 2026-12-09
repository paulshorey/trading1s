import { ChartLayout } from "@/ChartLayout";
import { PageLayout } from "@/PageLayout";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  TimeChart,
  TradingAxis,
  type Cursor,
  type Span,
  type TimeChartHandle,
  type View,
} from "@lib/research-charts";
import {
  levelFor,
  signals,
  type EventsData,
  type Run,
  type Timeline,
  type Trades,
  type WindowData,
} from "@/signals/data";
import { dayLabel, levelName, timeFormatter } from "@/signals/format";
import {
  buildContent,
  DEFAULTS,
  lowerBound,
  type Hover,
  type Settings,
} from "@/signals/panes";
import {
  Help,
  HoverCard,
  Inspector,
  LayersPanel,
  NoFront,
  SessionPanel,
  TradesPanel,
} from "@/signals/panels";
import { createStore } from "@/signals/store";
import "@/signals/signals.css";

const SETTINGS_KEY = "trading1s.signals.settings.v1";
const TOOLBAR = 46;
const PAD = 0.6;
const RANGES: [string, number | "session" | "all"][] = [
  ["15m", 900],
  ["1h", 3600],
  ["4h", 14400],
  ["1D", "session"],
  ["1W", 5],
  ["1M", 21],
  ["All", "all"],
];

type PanelName = "layers" | "trades" | "session" | null;

function readHash() {
  return new URLSearchParams(location.hash.slice(1));
}

function loadSettings(): Settings {
  try {
    const stored = JSON.parse(localStorage.getItem(SETTINGS_KEY) ?? "{}");
    return {
      ...DEFAULTS,
      ...stored,
      strips: { ...DEFAULTS.strips, ...stored.strips },
      panes: { ...DEFAULTS.panes, ...stored.panes },
    };
  } catch {
    return DEFAULTS;
  }
}

function Workspace({
  product,
  products,
  onProduct,
  timeline,
}: {
  product: string;
  products: string[];
  onProduct(product: string): void;
  timeline: Timeline;
}) {
  const hash = useMemo(readHash, []);
  const chart = useRef<TimeChartHandle>(null);
  const cursor = useMemo(() => createStore<Cursor | null>(null), []);
  const [settings, setSettings] = useState(loadSettings);
  const same = hash.get("p") === product;
  const [symbol, setSymbol] = useState((same && hash.get("s")) || "front");
  const [range, setRange] = useState<View | null>(null);
  const [width, setWidth] = useState(1200);
  const [data, setData] = useState<WindowData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>();
  const [events, setEvents] = useState<EventsData | null>(null);
  // Null until this product's run catalog has loaded; trades wait for it.
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [eventError, setEventError] = useState<string>();
  const [runsError, setRunsError] = useState<string>();
  const [run, setRun] = useState((same && hash.get("r")) || "");
  const [variant, setVariant] = useState((same && hash.get("v")) || "");
  const [trades, setTrades] = useState<Trades | null>(null);
  const [tradeState, setTradeState] = useState<{
    loading: boolean;
    error?: string;
  }>({ loading: false });
  const [selected, setSelected] = useState<number | null>(null);
  const [pinned, setPinned] = useState<number | null>(null);
  const [panel, setPanel] = useState<PanelName>(null);
  const [help, setHelp] = useState(false);
  const [weights, setWeights] = useState<Record<string, number>>();
  const loaded = useRef<{ key: string; u0: number; u1: number } | null>(null);

  const change = useCallback((patch: Partial<Settings>) => {
    setSettings((current) => {
      const next = { ...current, ...patch };
      localStorage.setItem(SETTINGS_KEY, JSON.stringify(next));
      return next;
    });
  }, []);

  const { axis, days } = useMemo(() => {
    const spans: Span[] = [];
    const days: { day: string; first: number; last: number }[] = [];
    timeline.sessions.forEach((session, i) => {
      const first = spans.length;
      for (const [start, end] of session.segments)
        spans.push({
          start,
          end,
          key: session.day,
          label: dayLabel(session.day, timeline.sessions[i - 1]?.day),
        });
      days.push({ day: session.day, first, last: spans.length - 1 });
    });
    return { axis: new TradingAxis(spans), days };
  }, [timeline]);

  const format = useMemo(() => timeFormatter(settings.zone), [settings.zone]);

  const dayView = useCallback(
    (index: number): View => {
      const entry = days[Math.max(0, Math.min(days.length - 1, index))];
      const last = axis.spans[entry.last];
      return {
        u0: axis.offsets[entry.first],
        u1: axis.offsets[entry.last] + last.end - last.start,
      };
    },
    [axis, days],
  );
  const dayAt = useCallback(
    (u: number) => {
      const key =
        axis.spans[axis.indexAt(Math.max(0, Math.min(u, axis.total - 1)))].key;
      return Math.max(
        0,
        days.findIndex((d) => d.day === key),
      );
    },
    [axis, days],
  );
  const center = range ? (range.u0 + range.u1) / 2 : axis.total;
  const today = days[dayAt(center)];
  const session = timeline.sessions[dayAt(center)];

  // Opening view: the range in the address, or the latest session.
  useEffect(() => {
    const a = Number(hash.get("a"));
    const b = Number(hash.get("b"));
    const view =
      hash.get("p") === product && a && b > a
        ? { u0: axis.toU(a), u1: axis.toU(b) }
        : dayView(days.length - 1);
    chart.current?.setView(view.u1 > view.u0 ? view : dayView(days.length - 1));
    setRange(chart.current?.getView() ?? view);
  }, [axis]); // eslint-disable-line react-hooks/exhaustive-deps

  const plan = useMemo(() => {
    if (!range) return null;
    const u0 = Math.max(0, range.u0);
    const u1 = Math.min(axis.total, range.u1);
    if (u1 <= u0) return null;
    const budget = Math.max(400, Math.min(1800, width / 1.2));
    let step =
      settings.resolution === "auto"
        ? levelFor(timeline.levels, u1 - u0, budget)
        : settings.resolution;
    const limit = timeline.bucket_limit / (1 + 2 * PAD);
    while ((u1 - u0) / step > limit) {
      const next = timeline.levels[timeline.levels.indexOf(step) + 1];
      if (!next) break;
      step = next;
    }
    return { u0, u1, step };
  }, [range, axis, width, settings.resolution, timeline]);

  // Load buckets around the view. The previous range stays on screen meanwhile.
  useEffect(() => {
    if (!plan) return;
    const key = `${product}|${symbol}|${plan.step}`;
    const have = loaded.current;
    if (
      have?.key === key &&
      (have.u0 <= plan.u0 || have.u0 <= 0) &&
      (have.u1 >= plan.u1 || have.u1 >= axis.total)
    ) {
      // A request for another range may just have been abandoned, or have failed.
      setLoading(false);
      setError(undefined);
      return;
    }
    const span = plan.u1 - plan.u0;
    const u0 = Math.max(0, plan.u0 - span * PAD);
    const u1 = Math.min(axis.total, plan.u1 + span * PAD);
    const controller = new AbortController();
    setLoading(true);
    signals
      .window(
        product,
        symbol,
        Math.floor(axis.toT(u0)),
        Math.ceil(axis.toT(u1)),
        plan.step,
        controller.signal,
      )
      .then((next) => {
        loaded.current = { key, u0, u1 };
        setData(next);
        setError(undefined);
        setLoading(false);
      })
      .catch((e: Error) => {
        if (controller.signal.aborted) return;
        setError(e.message);
        setLoading(false);
      });
    return () => controller.abort();
  }, [plan, product, symbol, axis]);

  // Events follow the loaded range, so a later pan that needs no new buckets keeps them.
  const eventWidth = useRef(width);
  eventWidth.current = width;
  const loadedStart = data?.start;
  const loadedEnd = data?.end;
  useEffect(() => {
    // Events belong to one loaded range: drop the previous range's while these load.
    setEvents(null);
    setEventError(undefined);
    if (loadedStart === undefined || loadedEnd === undefined) return;
    const controller = new AbortController();
    // Roughly one event per 55 pixels of the loaded range.
    const limit = Math.round(((1 + 2 * PAD) * eventWidth.current) / 55);
    signals
      .events(product, loadedStart, loadedEnd, limit, controller.signal)
      .then(setEvents)
      .catch(
        (e: Error) =>
          controller.signal.aborted || setEventError(`Events: ${e.message}`),
      );
    return () => controller.abort();
  }, [product, loadedStart, loadedEnd]);

  useEffect(() => {
    const controller = new AbortController();
    signals
      .runs(product, controller.signal)
      .then(setRuns)
      .catch((e: Error) => {
        // Keep the address's run: only a catalog that loaded can reject it.
        if (!controller.signal.aborted) setRunsError(e.message);
      });
    return () => controller.abort();
  }, [product]);

  useEffect(() => {
    setTrades(null);
    setSelected(null);
    if (!run || !variant || !runs) return setTradeState({ loading: false });
    // A shared address may name a run or portfolio this product does not publish.
    const known = runs.find((r) => r.id === run);
    if (!known || !Object.hasOwn(known.variants, variant)) {
      setRun("");
      setVariant("");
      return;
    }
    const controller = new AbortController();
    setTradeState({ loading: true });
    signals
      .trades(run, variant, controller.signal)
      .then((next) => {
        setTrades(next);
        setTradeState({ loading: false });
      })
      .catch(
        (e: Error) =>
          controller.signal.aborted ||
          setTradeState({ loading: false, error: e.message }),
      );
    return () => controller.abort();
  }, [run, variant, runs]);

  // Keep the address shareable.
  useEffect(() => {
    if (!range) return;
    const next = new URLSearchParams({
      p: product,
      s: symbol,
      a: String(Math.round(axis.toT(Math.max(0, range.u0)))),
      // The last scheduled second in view, so a session's end is not read as the next open.
      b: String(Math.round(axis.toT(Math.min(axis.total, range.u1) - 1) + 1)),
    });
    if (run && variant) {
      next.set("r", run);
      next.set("v", variant);
    }
    history.replaceState(null, "", "#" + next);
  }, [range, product, symbol, run, variant, axis]);

  const built = useMemo(
    () =>
      buildContent({
        timeline,
        axis,
        data,
        settings,
        trades,
        selected,
        pinned,
        events,
        symbol,
        inset: TOOLBAR,
        width,
      }),
    [
      timeline,
      axis,
      data,
      settings,
      trades,
      selected,
      pinned,
      events,
      symbol,
      width,
    ],
  );

  const changeSymbol = (next: string) => {
    setSymbol(next);
    setSelected(null);
    // A pin names one delivery's decision.
    setPinned(null);
  };

  const go = useCallback(
    (view: View, animate = true) => chart.current?.setView(view, animate),
    [],
  );
  const current = () => chart.current?.getView() ?? { u0: 0, u1: axis.total };
  const shift = (fraction: number) => {
    const view = current();
    const by = (view.u1 - view.u0) * fraction;
    go({ u0: view.u0 + by, u1: view.u1 + by });
  };
  const zoom = (factor: number) => {
    const view = current();
    const mid = (view.u0 + view.u1) / 2;
    const half = ((view.u1 - view.u0) * factor) / 2;
    go({ u0: mid - half, u1: mid + half });
  };
  const preset = (size: number | "session" | "all") => {
    const view = current();
    const mid = (view.u0 + view.u1) / 2;
    if (size === "all") return go({ u0: 0, u1: axis.total });
    if (size === "session") return go(dayView(dayAt(mid)));
    const span = size > 60 ? size : size * (axis.total / days.length);
    go({ u0: mid - span / 2, u1: mid + span / 2 });
  };
  const stepDay = (by: number) =>
    go(dayView(dayAt((current().u0 + current().u1) / 2) + by));
  const showTrade = useCallback(
    (index: number) => {
      if (!trades) return;
      setSelected(index);
      const a = axis.toU(trades.entry[index]);
      const b = axis.toU(trades.exit[index]);
      const span = Math.max(900, (b - a) * 5);
      go({ u0: (a + b) / 2 - span / 2, u1: (a + b) / 2 + span / 2 });
    },
    [trades, axis, go],
  );
  const stepTrade = (by: number) => {
    if (!trades?.entry.length) return;
    const from =
      selected ??
      lowerBound(trades.entry, axis.toT((current().u0 + current().u1) / 2)) -
        (by > 0 ? 1 : 0);
    showTrade(Math.max(0, Math.min(trades.entry.length - 1, from + by)));
  };

  const keys = useRef<(event: KeyboardEvent) => void>(() => undefined);
  keys.current = (event) => {
    const target = event.target as HTMLElement;
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    if (["INPUT", "SELECT", "TEXTAREA"].includes(target.tagName)) return;
    const toggle = (name: PanelName) =>
      setPanel((open) => (open === name ? null : name));
    const actions: Record<string, () => void> = {
      ArrowLeft: () => shift(-0.2),
      ArrowRight: () => shift(0.2),
      ArrowUp: () => zoom(0.6),
      ArrowDown: () => zoom(1 / 0.6),
      "+": () => zoom(0.6),
      "=": () => zoom(0.6),
      "-": () => zoom(1 / 0.6),
      "[": () => stepDay(-1),
      "]": () => stepDay(1),
      ",": () => stepTrade(-1),
      ".": () => stepTrade(1),
      f: () => preset("session"),
      a: () => preset("all"),
      l: () => toggle("layers"),
      t: () => toggle("trades"),
      s: () => toggle("session"),
      i: () => change({ inspector: !settings.inspector }),
      "?": () => setHelp(true),
      Escape: () => (pinned !== null ? setPinned(null) : setPanel(null)),
    };
    const action = actions[event.key];
    if (!action) return;
    event.preventDefault();
    action();
  };
  useEffect(() => {
    const listener = (event: KeyboardEvent) => keys.current(event);
    window.addEventListener("keydown", listener);
    return () => window.removeEventListener("keydown", listener);
  }, []);

  const contracts = useMemo(() => {
    const view = range ?? { u0: 0, u1: axis.total };
    const found = new Set<string>();
    for (let i = dayAt(view.u0); i <= dayAt(view.u1); i++)
      for (const name of timeline.sessions[i].contracts) found.add(name);
    if (symbol !== "front") found.add(symbol);
    return [...found].sort();
  }, [range, axis, timeline, symbol, dayAt]);

  const usedStep = data?.step ?? plan?.step;
  const inRange = useCallback(
    (t: number) => t >= axis.spans[0].start && t <= axis.spans.at(-1)!.end,
    [axis],
  );

  const navigation = (
    <>
      <a className="site-brand" href="/" title="Data catalog">
        Trading1s
      </a>
      <a href="/panel/?archive=1">Panel</a>
      <a href="/inventory/?archive=1">Inventory</a>
    </>
  );
  const status = (
    <>
      {loading && <span className="busy">Loading…</span>}
      {error && <span className="error">{error}</span>}
      {eventError && <span className="error">{eventError}</span>}
    </>
  );
  const notice = (
    <div className="archive-status" role="status">
      {status}
      {usedStep && <span>{levelName(usedStep)} buckets</span>}
      {data && <span>{data.t.length.toLocaleString()} loaded</span>}
      {symbol === "front" && !session.front && (
        <span>No front selected on {session.day}</span>
      )}
      {built.notes.length > 0 && (
        <button
          onClick={() => setPanel("layers")}
          title={built.notes.join("\n")}
        >
          {built.notes.length} note{built.notes.length > 1 ? "s" : ""}
        </button>
      )}
      {symbol === "front" &&
        !session.front &&
        !loading &&
        data &&
        !data.sessions.some((used) => used.day === session.day) && (
          <NoFront product={product} day={session.day} onPick={changeSymbol} />
        )}
    </div>
  );
  return (
    <ChartLayout
      className="workspace"
      navigation={navigation}
      notice={notice}
      controls={
        <div className="toolbar" role="toolbar" aria-label="Chart controls">
          <select
            aria-label="Product"
            value={product}
            onChange={(e) => onProduct(e.target.value)}
          >
            {products.map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
          <select
            aria-label="Contract"
            value={symbol}
            onChange={(e) => changeSymbol(e.target.value)}
          >
            <option value="front">
              Front{session.front ? ` · ${session.front}` : ""}
            </option>
            {contracts.map((name) => (
              <option key={name}>{name}</option>
            ))}
          </select>
          <span className="group">
            <button
              className="icon"
              aria-label="Previous session"
              title="Previous session  ["
              onClick={() => stepDay(-1)}
            >
              ‹
            </button>
            <input
              type="date"
              aria-label="Trade date"
              value={today.day}
              min={days[0].day}
              max={days.at(-1)!.day}
              onChange={(e) => {
                const index = days.findIndex((d) => d.day >= e.target.value);
                if (e.target.value)
                  go(dayView(index < 0 ? days.length - 1 : index));
              }}
            />
            <button
              className="icon"
              aria-label="Next session"
              title="Next session  ]"
              onClick={() => stepDay(1)}
            >
              ›
            </button>
          </span>
          <span className="group ranges">
            {RANGES.map(([label, size]) => (
              <button key={label} onClick={() => preset(size)}>
                {label}
              </button>
            ))}
          </span>
          <select
            aria-label="Bucket resolution"
            title="Bucket resolution"
            value={settings.resolution}
            onChange={(e) =>
              change({
                resolution:
                  e.target.value === "auto" ? "auto" : Number(e.target.value),
              })
            }
          >
            <option value="auto">
              Auto{usedStep ? ` · ${levelName(usedStep)}` : ""}
            </option>
            {timeline.levels.map((step) => (
              <option key={step} value={step}>
                {levelName(step)} buckets
              </option>
            ))}
          </select>
          <span className="spacer" />
          <span className="group">
            {(
              [
                ["layers", "Layers", "L"],
                [
                  "trades",
                  trades
                    ? `Trades · ${trades.entry.length.toLocaleString()}`
                    : "Trades",
                  "T",
                ],
                ["session", "Session", "S"],
              ] as const
            ).map(([name, label, key]) => (
              <button
                key={name}
                aria-pressed={panel === name}
                title={`${label}  ${key}`}
                onClick={() => setPanel(panel === name ? null : name)}
              >
                {label}
              </button>
            ))}
            <button
              aria-pressed={settings.inspector}
              title="Follow the cursor with every model input (click a bar to pin one)  I"
              onClick={() => change({ inspector: !settings.inspector })}
            >
              Inputs
            </button>
            <button
              className="icon"
              aria-label="Help"
              title="Help  ?"
              onClick={() => setHelp(true)}
            >
              ?
            </button>
          </span>
        </div>
      }
    >
      <TimeChart
        ref={chart}
        axis={axis}
        content={built.content}
        weights={weights}
        formatTime={format}
        label={`${product} price, RSI and model inputs over time`}
        onView={(view, settled) => {
          if (!settled) return;
          setRange(view);
          setWidth(chart.current?.plotWidth() ?? 1200);
        }}
        onCursor={cursor.set}
        onWeights={setWeights}
        onClick={(at) => {
          const trade = at.hits
            .map((h) => h.data as Hover)
            .find((h) => h.kind === "trade");
          if (trade?.kind === "trade") return setSelected(trade.index);
          setPinned((held) =>
            // Pin only buckets of the delivery chosen, not one still on screen from before.
            held === null && at.index !== null && data?.symbol === symbol
              ? data.t[at.index]
              : null,
          );
        }}
        onDoubleClick={(at) => go(dayView(dayAt(axis.toU(at.t))))}
      />

      {(settings.inspector || pinned !== null) && (
        <Inspector
          cursor={cursor}
          pinned={pinned}
          data={data}
          timeline={timeline}
          format={format}
          onClose={() => {
            setPinned(null);
            change({ inspector: false });
          }}
        />
      )}
      <HoverCard
        cursor={cursor}
        trades={trades}
        events={events}
        format={format}
      />
      {panel === "layers" && (
        <LayersPanel
          settings={settings}
          change={change}
          timeline={timeline}
          events={events}
          notes={built.notes}
          structure={Boolean(data?.structure)}
          onClose={() => setPanel(null)}
        />
      )}
      {panel === "trades" && (
        <TradesPanel
          runs={runs ?? []}
          run={run}
          variant={variant}
          trades={trades}
          loading={tradeState.loading}
          error={tradeState.error ?? runsError}
          selected={selected}
          format={format}
          inRange={inRange}
          onRun={(nextRun, nextVariant) => {
            setRun(nextRun);
            setVariant(nextVariant);
          }}
          onSelect={showTrade}
          viewStart={axis.toT(Math.max(0, range?.u0 ?? 0))}
          onClose={() => setPanel(null)}
        />
      )}
      {panel === "session" && (
        <SessionPanel
          product={product}
          day={today.day}
          format={format}
          onClose={() => setPanel(null)}
        />
      )}
      {help && <Help onClose={() => setHelp(false)} />}
    </ChartLayout>
  );
}

function Signals() {
  const [catalog, setCatalog] = useState<Record<string, string[]>>();
  const [choice, setChoice] = useState(() => readHash().get("p") ?? "");
  const [timeline, setTimeline] = useState<Timeline>();
  const [error, setError] = useState<string>();
  useEffect(() => {
    signals.catalog().then(setCatalog, (e: Error) => setError(e.message));
  }, []);
  const products = Object.keys(catalog ?? {}).sort();
  const product = products.includes(choice)
    ? choice
    : products.includes("GC")
      ? "GC"
      : products[0];
  useEffect(() => {
    if (!product) return;
    const controller = new AbortController();
    signals
      .timeline(product, controller.signal)
      .then(setTimeline, (e: Error) => {
        if (controller.signal.aborted) return;
        // A server started before this page was built does not know the route.
        setError(
          e.message === "Resource not found"
            ? "The research API is older than this page. Restart it (pnpm dev, or uv run research serve) to load the chart routes."
            : e.message,
        );
      });
    return () => controller.abort();
  }, [product]);
  if (timeline && timeline.product === product)
    return (
      <Workspace
        key={product}
        product={product}
        products={products}
        onProduct={setChoice}
        timeline={timeline}
      />
    );
  return (
    <PageLayout
      navigation={
        <>
          <a className="site-brand" href="/">
            Trading1s
          </a>
          <a href="/panel/?archive=1">Panel</a>
          <a href="/inventory/?archive=1">Inventory</a>
        </>
      }
      notice={
        <div role={error ? "alert" : "status"}>
          {error ||
            (catalog && !product
              ? "No sealed delivery feature sessions found. Publish a feature-view edition to open a chart."
              : "Loading the historical catalog…")}
        </div>
      }
    />
  );
}

createRoot(document.getElementById("root")!).render(<Signals />);
