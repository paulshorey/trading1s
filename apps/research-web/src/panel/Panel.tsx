import { ChartLayout } from "@/ChartLayout";
import { PageLayout } from "@/PageLayout";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  TimeChart,
  TradingAxis,
  type Span,
  type TimeChartHandle,
  type View,
} from "@lib/research-charts";
import { levelFor, type EventsData } from "@/signals/data";
import { dayLabel, levelName, timeFormatter, ZONES } from "@/signals/format";
import { Panel as Sheet } from "@/signals/panels";
import { lowerBound } from "@/signals/panes";
import {
  buildPanelContent,
  frameName,
  PANEL_DEFAULTS,
  STUDY_DEFAULTS,
  type PanelSettings,
  type StudySettings,
} from "@/panel/content";
import {
  panels,
  type BracketTrace,
  type PanelCatalog,
  type PanelPivots,
  type PanelStudy,
  type PanelTimeline,
  type PanelWindow,
  type VolatilityTrace,
} from "@/panel/data";
import { conditionNames, FindSheet, newReads, type Reads } from "@/panel/Find";
import { StudySheet } from "@/panel/Study";
import { unitName } from "@/units";
import "@/signals/signals.css";
import "@/panel/panel.css";

const SETTINGS_KEY = "trading1s.panel.settings.v1";
const TOOLBAR = 46;
const PAD = 0.6;
/** The most pivots of one frame the server sends for a loaded range; beyond it, a count. */
const PIVOT_LIMIT = 600;
const TRACE_LIMIT = 1500;
const NO_LABELS: string[] = [];
const RANGES: [string, number | "session" | "all"][] = [
  ["4h", 14400],
  ["1D", "session"],
  ["1W", 5],
  ["1M", 21],
  ["1Y", 252],
  ["All", "all"],
];

const readHash = () => new URLSearchParams(location.hash.slice(1));
const list = (text: string | null) =>
  text ? text.split(",").filter(Boolean) : null;

function loadSettings(): PanelSettings {
  let stored: Partial<PanelSettings> = {};
  try {
    stored = JSON.parse(localStorage.getItem(SETTINGS_KEY) ?? "{}");
  } catch {
    // Unreadable settings fall back to the defaults.
  }
  const hash = readHash();
  return {
    ...PANEL_DEFAULTS,
    ...stored,
    ladders: { ...PANEL_DEFAULTS.ladders, ...stored.ladders },
    // An address that names columns shows exactly those, and an empty list is a choice.
    columns: hash.has("c")
      ? (list(hash.get("c")) ?? [])
      : (stored.columns ?? PANEL_DEFAULTS.columns),
    labels: hash.has("c") ? (list(hash.get("o")) ?? []) : (stored.labels ?? []),
    where: hash.has("c") ? (hash.get("w") ?? "") : (stored.where ?? ""),
    study: {
      ...STUDY_DEFAULTS,
      ...stored.study,
      bracket: hash.has("br")
        ? (hash.get("br") ?? "")
        : hash.has("c")
          ? ""
          : (stored.study?.bracket ?? ""),
      volatility: hash.has("vl")
        ? (hash.get("vl") ?? "")
        : hash.has("c")
          ? ""
          : (stored.study?.volatility ?? ""),
    },
  };
}

function Picker({
  timeline,
  settings,
  change,
  onClose,
}: {
  timeline: PanelTimeline;
  settings: PanelSettings;
  change(patch: Partial<PanelSettings>): void;
  onClose(): void;
}) {
  const [find, setFind] = useState("");
  const chosen = settings.columns.length + settings.labels.length;
  const full = chosen >= timeline.column_limit;
  const match = (text: string) =>
    text.toLowerCase().includes(find.trim().toLowerCase());
  const families = useMemo(() => {
    const groups = new Map<string, PanelTimeline["features"]>();
    for (const feature of timeline.features)
      groups.set(feature[3], [...(groups.get(feature[3]) ?? []), feature]);
    return [...groups];
  }, [timeline]);
  const toggle = (key: "columns" | "labels", name: string, on: boolean) =>
    change({
      [key]: on
        ? [...settings[key], name]
        : settings[key].filter((n) => n !== name),
    });
  return (
    <Sheet title="Inputs and outcomes" wide onClose={onClose}>
      <input
        className="find"
        type="search"
        placeholder="Find an input"
        aria-label="Find an input"
        value={find}
        onChange={(e) => setFind(e.target.value)}
      />
      <p className="hint">
        {chosen} of {timeline.column_limit} drawn. An input is the value known
        at the bucket's last minute. An outcome is measured after it.{" "}
        <a href="/inventory/?archive=1">What each input has shown</a>
      </p>
      <h3>Timeframe ladders</h3>
      {timeline.ladders.map((ladder) => (
        <label className="check" key={ladder.id}>
          <input
            type="checkbox"
            checked={Boolean(settings.ladders[ladder.id])}
            onChange={(e) =>
              change({
                ladders: { ...settings.ladders, [ladder.id]: e.target.checked },
              })
            }
          />
          <span>{ladder.title}</span>
          <small>{ladder.rungs.join(" ")}</small>
        </label>
      ))}
      <h3>Chart</h3>
      {(
        [
          ["volume", "Volume"],
          ["events", "Calendar events"],
          ["sessions", "Session opens"],
        ] as const
      ).map(([key, label]) => (
        <label className="check" key={key}>
          <input
            type="checkbox"
            checked={settings[key]}
            onChange={(e) => change({ [key]: e.target.checked })}
          />
          <span>{label}</span>
        </label>
      ))}
      <label className="field">
        Price pivots
        <select
          value={settings.pivots}
          onChange={(e) => change({ pivots: Number(e.target.value) })}
        >
          <option value={0}>None</option>
          {timeline.pivot_frames.map((frame) => (
            <option key={frame} value={frame}>
              {frameName(frame)} frame
            </option>
          ))}
        </select>
      </label>
      <label className="field">
        Time zone
        <select
          value={settings.zone}
          onChange={(e) => change({ zone: e.target.value })}
        >
          {ZONES.map(([id, label]) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
        </select>
      </label>
      {families.map(([name, features]) => {
        const shown = features.filter(([n, , d]) => match(n) || match(d));
        if (!shown.length) return null;
        return (
          <section key={name}>
            <h3>{name}</h3>
            {shown.map(([n, unit, description]) => {
              const on = settings.columns.includes(n);
              return (
                <label
                  className="check"
                  key={n}
                  title={description}
                  aria-disabled={!on && full}
                >
                  <input
                    type="checkbox"
                    checked={on}
                    disabled={!on && full}
                    onChange={(e) => toggle("columns", n, e.target.checked)}
                  />
                  <span>{n}</span>
                  <small>{unitName(unit)}</small>
                </label>
              );
            })}
          </section>
        );
      })}
      <section className="hindsight">
        <h3>Outcomes, known only afterwards</h3>
        <p className="hint">
          A label measures what happened after the decision. It scores an idea
          and is never an input. Labels are hidden while a condition is shaded:
          outcomes where it held are read from What followed, which logs the
          look.
        </p>
        {timeline.labels
          .filter(([n, d]) => match(n) || match(d))
          .map(([n, description, unit]) => {
            const on = settings.labels.includes(n);
            return (
              <label
                className="check"
                key={n}
                title={description}
                aria-disabled={!on && full}
              >
                <input
                  type="checkbox"
                  checked={on}
                  disabled={!on && full}
                  onChange={(e) => toggle("labels", n, e.target.checked)}
                />
                <span>{n}</span>
                <small>{unitName(unit)}</small>
              </label>
            );
          })}
      </section>
    </Sheet>
  );
}

function Workspace({
  product,
  products,
  onProduct,
  timeline,
  reads,
  onStale,
}: {
  product: string;
  products: string[];
  onProduct(product: string): void;
  timeline: PanelTimeline;
  /** Outcome reads and cards, kept above the workspace. */
  reads: Reads;
  /** The server answered from a newer panel than this timeline describes. */
  onStale(product?: string, revision?: string): void;
}) {
  const hash = useMemo(readHash, []);
  const stale = useRef(false);
  const chart = useRef<TimeChartHandle>(null);
  const [settings, setSettings] = useState(loadSettings);
  const [range, setRange] = useState<View | null>(null);
  const [width, setWidth] = useState(1200);
  const [data, setData] = useState<PanelWindow | null>(null);
  /** The condition the loaded buckets were shaded for. */
  const [dataWhere, setDataWhere] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>();
  const [events, setEvents] = useState<EventsData | null>(null);
  const [pivots, setPivots] = useState<PanelPivots | null>(null);
  const [viewPivots, setViewPivots] = useState<PanelPivots | null>(null);
  const [picker, setPicker] = useState(false);
  const [finder, setFinder] = useState(false);
  const [studyOpen, setStudyOpen] = useState(false);
  const [studyList, setStudyList] = useState<PanelStudy[]>([]);
  const [studyRefresh, setStudyRefresh] = useState(0);
  const [studyListEpoch, setStudyListEpoch] = useState(0);
  const [studiesLoading, setStudiesLoading] = useState(false);
  const [listError, setListError] = useState<string>();
  const [bracketError, setBracketError] = useState<string>();
  const [volError, setVolError] = useState<string>();
  const [bracketTrace, setBracketTrace] = useState<BracketTrace | null>(null);
  const [viewBracketTrace, setViewBracketTrace] = useState<BracketTrace | null>(
    null,
  );
  const [volTrace, setVolTrace] = useState<VolatilityTrace | null>(null);
  const [tradeNote, setTradeNote] = useState<string>();
  const tradeIndex = useRef<number | null>(null);
  const bracketRetries = useRef(0);
  const volRetries = useRef(0);
  const [found, setFound] = useState<string>();
  /** The run start the view was last moved to, cleared on any separate navigation. */
  const anchor = useRef<number | null>(null);
  /** Counts jumps, condition changes and moves of the view made while a jump is pending:
   * an answer to an older one is dropped. */
  const jumps = useRef(0);
  const pending = useRef(false);
  const jumpAbort = useRef<AbortController | null>(null);
  useEffect(
    () => () => {
      jumps.current++;
      pending.current = false;
      jumpAbort.current?.abort();
    },
    [],
  );
  const [weights, setWeights] = useState<Record<string, number>>();
  const loaded = useRef<{ key: string; u0: number; u1: number } | null>(null);

  const change = useCallback((patch: Partial<PanelSettings>) => {
    setSettings((current) => {
      const next = { ...current, ...patch };
      localStorage.setItem(SETTINGS_KEY, JSON.stringify(next));
      return next;
    });
  }, []);

  const changeStudy = useCallback((patch: Partial<StudySettings>) => {
    setSettings((current) => {
      const next = { ...current, study: { ...current.study, ...patch } };
      localStorage.setItem(SETTINGS_KEY, JSON.stringify(next));
      return next;
    });
  }, []);

  // A column another product's panel lacks is dropped from the request, not from the choice.
  const known = useMemo(
    () => ({
      columns: new Set(timeline.features.map(([name]) => name)),
      labels: new Set(timeline.labels.map(([name]) => name)),
    }),
    [timeline],
  );
  const columns = useMemo(
    () => settings.columns.filter((name) => known.columns.has(name)),
    [settings.columns, known],
  );
  const chosenLabels = useMemo(
    () => settings.labels.filter((name) => known.labels.has(name)),
    [settings.labels, known],
  );
  // A condition naming an input this product's panel lacks is kept, but not sent.
  const absent = conditionNames(settings.where).filter(
    (name) => !known.columns.has(name),
  );
  const where = absent.length ? "" : settings.where;
  // Outcomes where a condition held are a look, logged only by the outcome card, so
  // chosen labels are kept but not drawn while a condition is shaded.
  const labels = useMemo(
    () => (where ? NO_LABELS : chosenLabels),
    [where, chosenLabels],
  );
  const labelsHidden = where !== "" && chosenLabels.length > 0;

  const { axis, days } = useMemo(() => {
    const spans: Span[] = [];
    const days: { day: string; first: number; last: number }[] = [];
    timeline.sessions.forEach((session) => {
      const first = spans.length;
      for (const [start, end] of session.segments)
        spans.push({
          start,
          end,
          key: session.day,
          // Twelve years fit in one view, so every label carries its year.
          label: dayLabel(session.day),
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
      // Sessions are in date order, so a binary search finds the day.
      let lo = 0;
      let hi = days.length - 1;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (days[mid].day < key!) lo = mid + 1;
        else hi = mid;
      }
      return lo;
    },
    [axis, days],
  );
  const center = range ? (range.u0 + range.u1) / 2 : axis.total;
  const today = days[dayAt(center)];

  // Opening view: the range in the address, or the latest month.
  useEffect(() => {
    const a = Number(hash.get("a"));
    const b = Number(hash.get("b"));
    const month = { u0: dayView(days.length - 21).u0, u1: axis.total };
    const view =
      hash.get("p") === product && a && b > a
        ? { u0: axis.toU(a), u1: axis.toU(b) }
        : month;
    chart.current?.setView(view.u1 > view.u0 ? view : month);
    setRange(chart.current?.getView() ?? view);
    edge.current = axis.toT(
      Math.min(axis.total, (chart.current?.getView() ?? view).u1),
    );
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
    const key = `${product}|${plan.step}|${columns.join(",")}|${labels.join(",")}|${where}`;
    const have = loaded.current;
    if (
      have?.key === key &&
      (have.u0 <= plan.u0 || have.u0 <= 0) &&
      (have.u1 >= plan.u1 || have.u1 >= axis.total)
    ) {
      setLoading(false);
      setError(undefined);
      return;
    }
    const span = plan.u1 - plan.u0;
    const u0 = Math.max(0, plan.u0 - span * PAD);
    const u1 = Math.min(axis.total, plan.u1 + span * PAD);
    const controller = new AbortController();
    setLoading(true);
    panels
      .window(
        product,
        Math.floor(axis.toT(u0)),
        Math.ceil(axis.toT(u1)),
        plan.step,
        columns,
        labels,
        timeline.revision,
        where,
        controller.signal,
      )
      .then((next) => {
        // Buckets of a rebuilt panel do not belong on this timeline's sessions and inputs.
        if (next.revision !== timeline.revision) {
          if (!stale.current) onStale();
          stale.current = true;
          return;
        }
        // The server widens a range to its bucket grid, and a day step to whole dates.
        loaded.current = next.t.length
          ? {
              key,
              u0: Math.min(u0, axis.toU(next.start)),
              u1: Math.max(u1, axis.toU(next.end)),
            }
          : { key, u0, u1 };
        setData(next);
        setDataWhere(where);
        setError(undefined);
        setLoading(false);
      })
      .catch((e: Error) => {
        if (controller.signal.aborted) return;
        setError(e.message);
        setLoading(false);
      });
    return () => controller.abort();
  }, [plan, product, axis, columns, labels, where, timeline.revision, onStale]);

  // Events follow the loaded range.
  const eventWidth = useRef(width);
  eventWidth.current = width;
  const loadedStart = data?.start;
  const loadedEnd = data?.end;
  useEffect(() => {
    setEvents(null);
    if (
      loadedStart === undefined ||
      loadedEnd === undefined ||
      !settings.events
    )
      return;
    const controller = new AbortController();
    const limit = Math.round(((1 + 2 * PAD) * eventWidth.current) / 55);
    panels
      .events(product, loadedStart, loadedEnd, limit, controller.signal)
      .then(setEvents)
      .catch(() => undefined);
    return () => controller.abort();
  }, [product, loadedStart, loadedEnd, settings.events]);

  // Pivots of the chosen frame follow the loaded range, from the timeline's panel only.
  const pivotFrame = timeline.pivot_frames.includes(settings.pivots)
    ? settings.pivots
    : 0;
  useEffect(() => {
    setPivots(null);
    if (loadedStart === undefined || loadedEnd === undefined || !pivotFrame)
      return;
    const controller = new AbortController();
    panels
      .pivots(
        product,
        loadedStart,
        loadedEnd,
        pivotFrame,
        PIVOT_LIMIT,
        timeline.revision,
        controller.signal,
      )
      .then((next) => {
        if (next.revision !== timeline.revision) {
          if (!stale.current) onStale();
          stale.current = true;
          return;
        }
        setPivots(next);
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, [product, loadedStart, loadedEnd, pivotFrame, timeline.revision, onStale]);
  // More than the limit in the loaded range, which reaches past the view on both sides:
  // ask again for the settled view alone, so the pivots appear once the view holds few
  // enough, even when zooming in keeps the loaded range.
  const overflow = pivots !== null && pivots.pivots === null;
  const viewStart =
    overflow && plan ? Math.floor(axis.toT(plan.u0)) : undefined;
  // Rounded down, as the drawn cutoff is: a confirmation in the second after the edge
  // must not count toward the limit.
  const viewEnd = overflow && plan ? Math.floor(axis.toT(plan.u1)) : undefined;
  useEffect(() => {
    setViewPivots(null);
    if (viewStart === undefined || viewEnd === undefined || !pivotFrame) return;
    const controller = new AbortController();
    panels
      .pivots(
        product,
        viewStart,
        viewEnd,
        pivotFrame,
        PIVOT_LIMIT,
        timeline.revision,
        controller.signal,
      )
      .then((next) => {
        if (next.revision !== timeline.revision) {
          if (!stale.current) onStale();
          stale.current = true;
          return;
        }
        setViewPivots(next);
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, [product, viewStart, viewEnd, pivotFrame, timeline.revision, onStale]);
  const shownPivots = pivots?.pivots ? pivots : (viewPivots ?? pivots);
  // The chart shows what was known at its right edge: a pivot confirmed after the last
  // visible second is not drawn, though its extreme is in view. The edge follows the view
  // while it moves. Pivots arrive in order of confirmation, so the drawn ones are a prefix,
  // and the page renders again only when a confirmation crosses the edge.
  const edge = useRef(Infinity);
  const confirmations = useMemo(
    () => shownPivots?.pivots?.map((pivot) => pivot[0]) ?? [],
    [shownPivots],
  );
  // Confirmations are whole seconds, so one at or before the edge is below its floor + 1.
  const countAt = useCallback(
    (at: number) => lowerBound(confirmations, Math.floor(at) + 1),
    [confirmations],
  );
  const [knownCount, setKnownCount] = useState(0);
  useEffect(() => setKnownCount(countAt(edge.current)), [countAt]);
  const followEdge = (view: View) => {
    edge.current = axis.toT(Math.min(axis.total, view.u1));
    const count = countAt(edge.current);
    if (count !== knownCount) setKnownCount(count);
  };
  const knownPivots = useMemo(
    () =>
      shownPivots?.pivots
        ? { ...shownPivots, pivots: shownPivots.pivots.slice(0, knownCount) }
        : shownPivots,
    [shownPivots, knownCount],
  );

  // Traced studies built on this product's current panel.
  useEffect(() => {
    const controller = new AbortController();
    setStudiesLoading(true);
    setListError(undefined);
    panels
      .studies(product, timeline.revision, controller.signal)
      .then((next) => {
        if (next.revision !== timeline.revision) {
          if (!stale.current) onStale();
          stale.current = true;
          return;
        }
        setStudyList(next.studies);
        setStudyListEpoch((n) => n + 1);
        setStudiesLoading(false);
      })
      .catch((e: Error) => {
        if (controller.signal.aborted) return;
        setListError(e.message);
        setStudiesLoading(false);
      });
    return () => controller.abort();
  }, [product, timeline.revision, studyRefresh, onStale]);

  const activeBracketStudy = useMemo(
    () =>
      studyList.find(
        (s) => s.study === "bracket" && s.id === settings.study.bracket,
      ) ?? null,
    [studyList, settings.study.bracket],
  );
  const activeVolStudy = useMemo(
    () =>
      studyList.find(
        (s) => s.study === "volatility" && s.id === settings.study.volatility,
      ) ?? null,
    [studyList, settings.study.volatility],
  );
  const activeBracket = activeBracketStudy?.id ?? "";
  const activeBracketDigest = activeBracketStudy?.summary_sha256 ?? "";
  const activeVol = activeVolStudy?.id ?? "";
  const activeVolDigest = activeVolStudy?.summary_sha256 ?? "";
  useEffect(() => {
    bracketRetries.current = 0;
    setBracketError(undefined);
  }, [activeBracket]);
  useEffect(() => {
    tradeIndex.current = null;
    setTradeNote(undefined);
  }, [activeBracket, activeBracketDigest, where]);
  useEffect(() => {
    volRetries.current = 0;
    setVolError(undefined);
  }, [activeVol]);
  // Like outcome labels, study traces carry realized outcomes and are suspended while a
  // Find condition is shaded so conditional outcomes are read only through What followed.
  const studiesHidden =
    where !== "" && (activeBracket !== "" || activeVol !== "");

  useEffect(() => {
    setBracketTrace(null);
    setViewBracketTrace(null);
    if (
      where ||
      !activeBracket ||
      !activeBracketDigest ||
      loadedStart === undefined ||
      loadedEnd === undefined
    )
      return;
    const controller = new AbortController();
    panels
      .trace<BracketTrace>(
        product,
        activeBracket,
        loadedStart,
        loadedEnd,
        timeline.revision,
        activeBracketDigest,
        TRACE_LIMIT,
        controller.signal,
      )
      .then((next) => {
        if (next.revision !== timeline.revision) {
          if (!stale.current) onStale();
          stale.current = true;
          return;
        }
        if (
          next.digest_changed ||
          next.summary_sha256 !== activeBracketDigest
        ) {
          if (bracketRetries.current < 2) {
            bracketRetries.current++;
            setStudyRefresh((n) => n + 1);
          } else {
            setBracketError("Bracket run changed repeatedly while loading");
          }
          return;
        }
        // Only reset bracket retries once the full decision payload arrived (not when
        // `decisions === null` still requires the visible-range fallback request).
        if (next.decisions !== null) {
          bracketRetries.current = 0;
          setBracketError(undefined);
        }
        setBracketTrace(next);
      })
      .catch((e: Error) => {
        if (!controller.signal.aborted) setBracketError(e.message);
      });
    return () => controller.abort();
  }, [
    where,
    product,
    activeBracket,
    activeBracketDigest,
    studyListEpoch,
    loadedStart,
    loadedEnd,
    timeline.revision,
    onStale,
  ]);

  // If the padded loaded range exceeded the decision limit, retry for the visible view
  // alone (as pivots do) so zooming in draws markers immediately.
  const traceOverflow =
    !where && bracketTrace !== null && bracketTrace.decisions === null;
  const traceViewStart =
    traceOverflow && plan ? Math.floor(axis.toT(plan.u0)) : undefined;
  const traceViewEnd =
    traceOverflow && plan ? Math.ceil(axis.toT(plan.u1)) : undefined;
  useEffect(() => {
    setViewBracketTrace(null);
    if (
      where ||
      !activeBracket ||
      !activeBracketDigest ||
      traceViewStart === undefined ||
      traceViewEnd === undefined
    )
      return;
    const controller = new AbortController();
    panels
      .trace<BracketTrace>(
        product,
        activeBracket,
        traceViewStart,
        traceViewEnd,
        timeline.revision,
        activeBracketDigest,
        TRACE_LIMIT,
        controller.signal,
      )
      .then((next) => {
        if (next.revision !== timeline.revision) {
          if (!stale.current) onStale();
          stale.current = true;
          return;
        }
        if (
          next.digest_changed ||
          next.summary_sha256 !== activeBracketDigest
        ) {
          if (bracketRetries.current < 2) {
            bracketRetries.current++;
            setStudyRefresh((n) => n + 1);
          } else {
            setBracketError("Bracket run changed repeatedly while loading");
          }
          return;
        }
        bracketRetries.current = 0;
        setBracketError(undefined);
        setViewBracketTrace(next);
      })
      .catch((e: Error) => {
        if (!controller.signal.aborted) setBracketError(e.message);
      });
    return () => controller.abort();
  }, [
    where,
    product,
    activeBracket,
    activeBracketDigest,
    traceViewStart,
    traceViewEnd,
    timeline.revision,
    onStale,
  ]);
  const shownBracketTrace = where
    ? null
    : bracketTrace?.decisions
      ? bracketTrace
      : (viewBracketTrace ?? bracketTrace);

  useEffect(() => {
    setVolTrace(null);
    if (
      where ||
      !activeVol ||
      !activeVolDigest ||
      loadedStart === undefined ||
      loadedEnd === undefined
    )
      return;
    const controller = new AbortController();
    panels
      .trace<VolatilityTrace>(
        product,
        activeVol,
        loadedStart,
        loadedEnd,
        timeline.revision,
        activeVolDigest,
        TRACE_LIMIT,
        controller.signal,
      )
      .then((next) => {
        if (next.revision !== timeline.revision) {
          if (!stale.current) onStale();
          stale.current = true;
          return;
        }
        if (next.digest_changed || next.summary_sha256 !== activeVolDigest) {
          if (volRetries.current < 2) {
            volRetries.current++;
            setStudyRefresh((n) => n + 1);
          } else {
            setVolError("Volatility run changed repeatedly while loading");
          }
          return;
        }
        volRetries.current = 0;
        setVolError(undefined);
        setVolTrace(next);
      })
      .catch((e: Error) => {
        if (!controller.signal.aborted) setVolError(e.message);
      });
    return () => controller.abort();
  }, [
    where,
    product,
    activeVol,
    activeVolDigest,
    studyListEpoch,
    loadedStart,
    loadedEnd,
    timeline.revision,
    onStale,
  ]);
  const shownVolTrace = where ? null : volTrace;
  const studiesError =
    [listError, bracketError, volError].filter(Boolean).join(" · ") ||
    undefined;

  // Keep the address shareable.
  useEffect(() => {
    if (!range) return;
    const next = new URLSearchParams({
      p: product,
      a: String(Math.round(axis.toT(Math.max(0, range.u0)))),
      b: String(Math.round(axis.toT(Math.min(axis.total, range.u1) - 1) + 1)),
      c: settings.columns.join(","),
    });
    if (settings.labels.length) next.set("o", settings.labels.join(","));
    if (settings.where) next.set("w", settings.where);
    if (settings.study.bracket) next.set("br", settings.study.bracket);
    if (settings.study.volatility) next.set("vl", settings.study.volatility);
    history.replaceState(
      null,
      "",
      "#" + next.toString().replaceAll("%2C", ","),
    );
  }, [
    range,
    product,
    axis,
    settings.columns,
    settings.labels,
    settings.where,
    settings.study.bracket,
    settings.study.volatility,
  ]);

  // The panel's countdowns were computed from one calendar edition. Markers from another
  // could sit where the inputs say no event was, so they are not drawn.
  const otherEdition =
    events !== null && events.edition !== timeline.calendar_edition;
  const shownEvents = otherEdition ? null : events;
  const visibleRange = useMemo<[number, number] | null>(
    () =>
      plan
        ? [Math.floor(axis.toT(plan.u0)), Math.ceil(axis.toT(plan.u1))]
        : null,
    [axis, plan],
  );
  const built = useMemo(
    () =>
      buildPanelContent({
        timeline,
        axis,
        // Shading for another condition is not drawn while the new one loads or fails.
        data:
          data && dataWhere !== where
            ? { ...data, match: undefined, condition: undefined }
            : data,
        settings: { ...settings, columns, labels, pivots: pivotFrame },
        pivots: knownPivots,
        events: shownEvents,
        bracketTrace: shownBracketTrace,
        volTrace: shownVolTrace,
        visibleRange,
        inset: TOOLBAR,
        format,
      }),
    [
      timeline,
      axis,
      data,
      dataWhere,
      where,
      settings,
      columns,
      labels,
      pivotFrame,
      knownPivots,
      shownEvents,
      shownBracketTrace,
      shownVolTrace,
      visibleRange,
      format,
    ],
  );

  // A newer navigation command cancels a pending jump at once, before its animation
  // reports a move of the view, and clears both the stretch cursor and ledger trade cursor.
  const leaveJump = useCallback(() => {
    anchor.current = null;
    tradeIndex.current = null;
    setTradeNote(undefined);
    if (pending.current) {
      jumps.current++;
      pending.current = false;
    }
  }, []);
  const go = useCallback(
    (view: View, animate = true) => {
      leaveJump();
      chart.current?.setView(view, animate);
    },
    [leaveJump],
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
    const span = size > 300 ? size : size * (axis.total / days.length);
    go({ u0: mid - span / 2, u1: mid + span / 2 });
  };
  const stepDay = (by: number) =>
    go(dayView(dayAt((current().u0 + current().u1) / 2) + by));
  // Centre the view on the first minute of the next or previous stretch of the condition.
  const jump = (by: 1 | -1) => {
    if (!where) {
      setFinder(true);
      return;
    }
    tradeIndex.current = null;
    const ticket = ++jumps.current;
    pending.current = true;
    jumpAbort.current?.abort();
    const controller = new AbortController();
    jumpAbort.current = controller;
    const view = current();
    const mid = (view.u0 + view.u1) / 2;
    const from =
      anchor.current ??
      Math.round(axis.toT(Math.max(0, Math.min(axis.total - 1, mid))));
    panels
      .find(
        product,
        where,
        by > 0 ? { after: from } : { before: from },
        timeline.revision,
        controller.signal,
      )
      .then((next) => {
        if (ticket !== jumps.current) return;
        pending.current = false;
        if (next.revision !== timeline.revision) {
          if (!stale.current) onStale();
          stale.current = true;
          return;
        }
        if (next.at == null) {
          setFound(`No ${by > 0 ? "later" : "earlier"} stretch of ${where}`);
          return;
        }
        const u = axis.toU(next.at - 30);
        const now = current();
        const half = (now.u1 - now.u0) / 2;
        anchor.current = next.at;
        // Scheduled minutes: a stretch can continue across a closure.
        setFound(
          `${format(next.at, "full")} · held ${next.length} scheduled min · ${next.runs!.toLocaleString()} stretches in all`,
        );
        chart.current?.setView({ u0: u - half, u1: u + half }, true);
      })
      .catch((e: Error) => {
        if (ticket !== jumps.current) return;
        pending.current = false;
        setFound(e.message);
      });
  };
  const applyWhere = (next: string) => {
    jumps.current++;
    pending.current = false;
    jumpAbort.current?.abort();
    anchor.current = null;
    tradeIndex.current = null;
    setTradeNote(undefined);
    setFound(undefined);
    change({ where: next });
  };

  const stepTrade = (by: 1 | -1) => {
    const eq = shownBracketTrace?.equity;
    if (!eq || !eq.entry_t.length) return;
    let idx: number;
    if (
      tradeIndex.current !== null &&
      tradeIndex.current >= 0 &&
      tradeIndex.current < eq.entry_t.length
    ) {
      idx = tradeIndex.current + by;
    } else {
      const view = current();
      const midT = axis.toT(
        Math.max(0, Math.min(axis.total - 1, (view.u0 + view.u1) / 2)),
      );
      if (by > 0) {
        idx = lowerBound(eq.entry_t, Math.floor(midT) + 1);
      } else {
        idx = lowerBound(eq.entry_t, midT) - 1;
      }
    }
    if (idx < 0 || idx >= eq.entry_t.length) {
      setTradeNote(
        `No ${by > 0 ? "later" : "earlier"} ledger trade in this run`,
      );
      return;
    }
    leaveJump();
    tradeIndex.current = idx;
    const view = current();
    const targetT = eq.entry_t[idx];
    const u = axis.toU(targetT);
    const span = Math.min(view.u1 - view.u0, 8 * 3600);
    const half = Math.max(span / 2, 1800);
    const usd = eq.trade_usd[idx] ?? 0;
    const sign = usd > 0 ? "+" : usd < 0 ? "−" : "";
    setTradeNote(
      `Ledger trade ${idx + 1} of ${eq.trades}: ${format(targetT, "full")} · ${sign}$${Math.abs(Math.round(usd)).toLocaleString()}`,
    );
    chart.current?.setView({ u0: u - half, u1: u + half }, true);
  };

  const keys = useRef<(event: KeyboardEvent) => void>(() => undefined);
  keys.current = (event) => {
    const target = event.target as HTMLElement;
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    // Escape closes the picker from inside its search box and checkboxes too.
    if (event.key === "Escape" && (picker || finder || studyOpen)) {
      event.preventDefault();
      setPicker(false);
      setFinder(false);
      setStudyOpen(false);
      return;
    }
    if (["INPUT", "SELECT", "TEXTAREA"].includes(target.tagName)) return;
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
      f: () => preset("session"),
      a: () => preset("all"),
      i: () => {
        setFinder(false);
        setStudyOpen(false);
        setPicker((open) => !open);
      },
      w: () => {
        setPicker(false);
        setStudyOpen(false);
        setFinder((open) => !open);
      },
      s: () => {
        setPicker(false);
        setFinder(false);
        setStudyOpen((open) => !open);
      },
      ",": () => jump(-1),
      ".": () => jump(1),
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

  const usedStep = data?.step ?? plan?.step;
  const missing = settings.columns.filter((name) => !known.columns.has(name));

  const navigation = (
    <>
      <a className="site-brand" href="/" title="Data catalog">
        Trading1s
      </a>
      <a href="/inventory/?archive=1">Inventory</a>
      <a href="/signals/?archive=1">Signals</a>
    </>
  );
  const status = (
    <>
      {loading && <span className="busy">Loading…</span>}
      {error && <span className="error">{error}</span>}
      {labels.length > 0 && <span className="hindsight">outcomes shown</span>}
      {labelsHidden && (
        <span title="Outcomes where the condition held are read from What followed, which logs the look">
          outcomes hidden while shading
        </span>
      )}
      {studiesHidden && (
        <span title="Outcomes where the condition held are read from What followed, which logs the look">
          study traces hidden while shading
        </span>
      )}
      {absent.length > 0 && (
        <span className="error">
          The condition names {absent.join(", ")}, not in the {product} panel
        </span>
      )}
    </>
  );
  const notice = (
    <div className="archive-status" role="status">
      <span>Research panel · one minute · no fills</span>
      {usedStep && <span>{levelName(usedStep)} buckets</span>}
      {data && <span>{data.t.length.toLocaleString()} loaded</span>}
      {missing.length > 0 && (
        <span title={missing.join(", ")}>
          {missing.length} chosen input{missing.length > 1 ? "s" : ""} not in
          the {product} panel
        </span>
      )}
      {status}
      {found && <span>{found}</span>}
      {otherEdition && (
        <span title="Rebuild the panel to draw the current calendar">
          Events hidden: the calendar edition differs from the panel's
        </span>
      )}
      {built.notes.map((note) => (
        <span key={note}>{note}</span>
      ))}
    </div>
  );
  return (
    <ChartLayout
      className="workspace panel-view"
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
          <span className="group">
            <button
              className="icon"
              aria-label="Previous date"
              title="Previous date  ["
              onClick={() => stepDay(-1)}
            >
              ‹
            </button>
            <input
              type="date"
              aria-label="Clearing date"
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
              aria-label="Next date"
              title="Next date  ]"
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
            <button
              aria-pressed={studyOpen}
              title="Show rules, forecasts and ledger from a stored study  S"
              onClick={() => {
                setPicker(false);
                setFinder(false);
                setStudyOpen(!studyOpen);
              }}
            >
              {activeBracket || activeVol
                ? "Study ✓"
                : studyList.length
                  ? `Study · ${studyList.length}`
                  : "Study"}
            </button>
            <button
              aria-pressed={finder}
              title="Find where a condition held  W"
              onClick={() => {
                setPicker(false);
                setStudyOpen(false);
                setFinder(!finder);
              }}
            >
              {settings.where ? "Where ✓" : "Find where"}
            </button>
            {settings.where && (
              <>
                <button
                  className="icon"
                  aria-label="Previous stretch"
                  title="Previous stretch where it held  ,"
                  onClick={() => jump(-1)}
                >
                  ◀
                </button>
                <button
                  className="icon"
                  aria-label="Next stretch"
                  title="Next stretch where it held  ."
                  onClick={() => jump(1)}
                >
                  ▶
                </button>
              </>
            )}
            <button
              aria-pressed={picker}
              title="Choose inputs, ladders and outcomes  I"
              onClick={() => {
                setFinder(false);
                setStudyOpen(false);
                setPicker(!picker);
              }}
            >
              Inputs · {columns.length}
              {labels.length > 0 && ` · outcomes ${labels.length}`}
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
        label={`${product} front contract with research panel inputs over time`}
        onNavigate={leaveJump}
        onView={(view, settled) => {
          // A gesture moving the view cancels a pending jump and clears the stretch
          // cursor. A settled report only closes an earlier move, which must not cancel
          // a newer jump or clear its cursor.
          if (!settled) leaveJump();
          followEdge(view);
          if (!settled) return;
          setRange(view);
          setWidth(chart.current?.plotWidth() ?? 1200);
        }}
        onWeights={setWeights}
        onDoubleClick={(at) => go(dayView(dayAt(axis.toU(at.t))))}
      />

      {picker && (
        <Picker
          timeline={timeline}
          settings={settings}
          change={change}
          onClose={() => setPicker(false)}
        />
      )}
      {finder && (
        <FindSheet
          timeline={timeline}
          product={product}
          products={products}
          where={settings.where}
          reads={reads}
          onApply={applyWhere}
          onStale={onStale}
          onClose={() => setFinder(false)}
        />
      )}
      {studyOpen && (
        <StudySheet
          product={product}
          studies={studyList}
          loading={studiesLoading}
          error={studiesError}
          settings={settings.study}
          bracketTrace={shownBracketTrace}
          volTrace={shownVolTrace}
          tradeNote={tradeNote}
          hiddenByCondition={studiesHidden}
          onChange={changeStudy}
          onStepTrade={stepTrade}
          onClose={() => setStudyOpen(false)}
        />
      )}
    </ChartLayout>
  );
}

function PanelExplorer() {
  const [catalog, setCatalog] = useState<PanelCatalog>();
  const [choice, setChoice] = useState(() => readHash().get("p") ?? "");
  const [timeline, setTimeline] = useState<PanelTimeline>();
  const [error, setError] = useState<string>();
  // Counts panel rebuilds seen and addresses followed, so each starts from a fresh view.
  const [rebuilt, setRebuilt] = useState(0);
  const [visit, setVisit] = useState(0);
  // Outcome reads outlive a product's workspace, so a late card is not lost.
  const reads = useRef(newReads()).current;
  const active = useRef<{ product: string; revision: string } | null>(null);
  active.current = timeline
    ? { product: timeline.product, revision: timeline.revision }
    : null;
  // The stale chart goes at once: the wait and any failure are shown in its place.
  // When a product and revision are named, ignore stale reports from a workspace the user
  // has already left.
  const reload = useCallback((forProduct?: string, forRevision?: string) => {
    if (
      forProduct &&
      active.current &&
      (active.current.product !== forProduct ||
        (forRevision && active.current.revision !== forRevision))
    )
      return;
    setTimeline(undefined);
    setError(undefined);
    setRebuilt((n) => n + 1);
  }, []);
  useEffect(() => {
    // The page rewrites its own address without this event, so it marks a followed link.
    const follow = () => {
      setChoice(readHash().get("p") ?? "");
      setVisit((n) => n + 1);
    };
    window.addEventListener("hashchange", follow);
    return () => window.removeEventListener("hashchange", follow);
  }, []);
  useEffect(() => {
    panels
      .catalog()
      .then(setCatalog, (e: Error) =>
        setError(
          e.message === "Resource not found"
            ? "The research API is older than this page. Restart it (pnpm dev, or uv run research serve)."
            : e.message,
        ),
      );
  }, []);
  const products = Object.keys(catalog ?? {}).sort();
  const product = products.includes(choice)
    ? choice
    : products.includes("NQ")
      ? "NQ"
      : products[0];
  useEffect(() => {
    if (!product) return;
    const controller = new AbortController();
    panels.timeline(product, controller.signal).then(
      (next) => {
        setError(undefined);
        setTimeline(next);
      },
      (e: Error) => {
        if (!controller.signal.aborted) setError(e.message);
      },
    );
    return () => controller.abort();
  }, [product, rebuilt]);
  if (timeline && timeline.product === product)
    return (
      <Workspace
        key={`${product}|${timeline.revision}|${visit}`}
        product={product}
        products={products}
        onProduct={setChoice}
        timeline={timeline}
        reads={reads}
        onStale={reload}
      />
    );
  return (
    <PageLayout
      navigation={
        <>
          <a className="site-brand" href="/">
            Trading1s
          </a>
          <a href="/inventory/?archive=1">Inventory</a>
          <a href="/signals/?archive=1">Signals</a>
        </>
      }
      notice={
        <div className="panel-notice">
          <p role={error ? "alert" : "status"}>
            {error ||
              (catalog && !product
                ? "No research panel found. Build one with: uv run research panel ES NQ CL GC ZN 6E"
                : "Loading the research panel…")}
          </p>
          {error && catalog && product && (
            <button onClick={() => reload()}>Try again</button>
          )}
        </div>
      }
    />
  );
}

createRoot(document.getElementById("root")!).render(<PanelExplorer />);
