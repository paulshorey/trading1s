import type { ReactNode } from "react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  PRICE_CANDLE,
  TimeChart,
  type Content,
  type Layer,
  type Pane,
  type TimeChartHandle,
  type View,
  type VLine,
} from "@lib/research-charts";
import { api } from "@/api";
import {
  OpportunityBar,
  opportunityHit,
  opportunityLines,
  type OpportunityResponse,
} from "@/seconds/Opportunities";
import { ChartInputs } from "@/seconds/ChartInputs";
import { ChartLayout } from "@/ChartLayout";
import {
  CasebookDrawer,
  SnapshotDrawer,
  type CopyCoordinator,
} from "@/seconds/AiTools";
import { timeFormatter } from "@/signals/format";
import {
  buildInspectQuery,
  isDiscreteFeature,
  parseDerivedPivotSeries,
  parsePivotFrame,
  parsePivotSensitivity,
  parseUtcInput,
  sessionOpenView,
  useData,
  useLocation,
  useTimelineView,
  viewBounds,
  warmupDetail,
  type Annotation,
  type CalendarEvent,
  type DerivedPivotSeries,
  type EventsResponse,
  type ExactPoint,
  type FindResponse,
  type InspectResponse,
  type PivotFrame,
  type PivotRecord,
  type PivotSensitivity,
  type PivotsResponse,
  type PivotTrendSeries,
  type ProvisionalPivot,
  type ReplayRunsResponse,
  type ReplayTrade,
  type ReplayTradesResponse,
  type Session,
  type SessionWarmup,
  type Timeline,
} from "@/seconds/data";
import {
  buildSymbolSpans,
  formatRunOption,
  isReplayCompatible,
  pivotOverlayLayers,
  replayEquityPane,
  replayRunBounds,
  replayTradeLayers,
  symbolMatchesAt,
  trendValueAt,
  type SymbolSpan,
} from "@/seconds/overlays";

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
  match?: (number | null)[];
};
const format = timeFormatter("UTC");
const levels = [1, 5, 15, 30, 60, 300, 900, 3600, 14400, 86400];

function effectiveStep(v: View, manual: number): number {
  const span = v.u1 - v.u0;
  const minStep = span / 4500;
  return (
    levels.find((l) => l >= Math.max(minStep, manual || span / 1200)) ?? 86400
  );
}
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
function exactDecisionStatus(point: ExactPoint) {
  if (point.status === "pre_roll") return "Outgoing clearing session excluded";
  if (point.status === "post_roll") return "Incoming clearing session excluded";
  if (point.status === "abstain") {
    const detail = point.reason && abstentionReason[point.reason];
    return detail ? `No eligible delivery · ${detail}` : "No eligible delivery";
  }
  if (!point.covered) return "Coverage unavailable for this second";
  return point.eligible ? "Decision eligible" : "Selected inputs unavailable";
}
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
function stripColor(value: number | null | undefined): string | null {
  if (value === null || value === undefined) return null;
  if (value > 0) return "#53b896";
  if (value < 0) return "#df7360";
  return "#4b5a63";
}
function referenceLines(name: string): Layer | null {
  if (/^rsi_(1|15|60)$/.test(name)) {
    return {
      type: "hlines",
      items: [
        { y: 70, color: "#768a9444", dash: [3, 3] },
        { y: 50, color: "#768a9433", dash: [2, 4] },
        { y: 30, color: "#768a9444", dash: [3, 3] },
      ],
    };
  }
  if (
    /^(mom_|ret_atr_|flow_|rsi_change_|support_distance_|peer_)/.test(name) ||
    name === "prev_high" ||
    name === "prev_low" ||
    name === "from_open"
  ) {
    return {
      type: "hlines",
      items: [{ y: 0, color: "#768a9444", dash: [3, 3] }],
    };
  }
  return null;
}
function content(
  blocks: Block[],
  names: string[],
  timeline: Timeline,
  step: number,
  pivotEdge: number,
  sessions: Session[],
  symbolSpans: readonly SymbolSpan[],
  pinned: number | null,
  events: CalendarEvent[],
  annotations: Annotation[],
  where: string,
  pivotFrame: PivotFrame,
  pivotSensitivity: PivotSensitivity,
  derivedPivots: DerivedPivotSeries,
  pricePivots: PivotRecord[],
  priceProvisional: ProvisionalPivot | null,
  rsiPivots: PivotRecord[],
  derivedPivotRecords: PivotRecord[],
  derivedProvisional: ProvisionalPivot | null,
  derivedTrend: PivotTrendSeries | null,
  derivedAvailable: boolean,
  replayTrades: ReplayTrade[],
  replayTradesData: ReplayTradesResponse | null,
  moveLines: VLine[],
): Content {
  const snap = blocks.flatMap((b) => b.t);
  const snapStarts = blocks.flatMap((b) => b.start);
  const replayLayers = replayTradeLayers(replayTrades, symbolSpans);
  const prices: Layer[] = [
    ...blocks.map(
      (b): Layer => ({
        type: "candles",
        t: b.t,
        o: b.ohlc.map((v) => v[0]),
        h: b.ohlc.map((v) => v[1]),
        l: b.ohlc.map((v) => v[2]),
        c: b.ohlc.map((v) => v[3]),
        step,
        up: PRICE_CANDLE,
        down: PRICE_CANDLE,
      }),
    ),
    ...(pivotFrame
      ? pivotOverlayLayers(
          pricePivots,
          pivotEdge,
          symbolSpans,
          priceProvisional,
        )
      : []),
    ...replayLayers,
  ];

  const discrete: string[] = [];
  const continuous: string[] = [];
  for (const name of names) {
    if (isDiscreteFeature(name, timeline.features[name])) discrete.push(name);
    else continuous.push(name);
  }

  const hasMatch = Boolean(where) && blocks.some((b) => b.match !== undefined);
  const matchBands = hasMatch
    ? blocks.flatMap((b) =>
        (b.match ?? []).flatMap((share, i) => {
          if (share === null || share <= 0) return [];
          const alpha = Math.round(28 + Math.min(1, share) * 72)
            .toString(16)
            .padStart(2, "0");
          return [{ t0: b.start[i], t1: b.t[i], color: `#63c7a9${alpha}` }];
        }),
      )
    : [];

  const hasRenderedBracketBoxes = replayLayers.some(
    (layer) => layer.type === "boxes" && layer.items.length > 0,
  );
  const panes: Pane[] = [
    {
      id: "price",
      title: "Price",
      weight: 3,
      layers: prices,
      vlines: moveLines,
      legend: hasRenderedBracketBoxes
        ? () => [
            {
              label: "boxes",
              value: "initial brackets",
              color: "#b7c8ce",
            },
          ]
        : undefined,
    },
  ];

  const hasDerivedStrip = Boolean(derivedPivots && derivedAvailable);
  if (discrete.length > 0 || hasMatch || hasDerivedStrip) {
    const rowCount =
      discrete.length + (hasMatch ? 1 : 0) + (hasDerivedStrip ? 1 : 0);
    panes.push({
      id: "signals",
      title: "Signals",
      height: Math.max(44, rowCount * 16 + 18),
      layers: blocks.map((b): Layer => {
        const rows = discrete.map((name) => ({
          label: name,
          color: (i: number) => stripColor(b.columns[name]?.[i]),
        }));
        if (hasDerivedStrip) {
          rows.push({
            label: `${derivedPivots}_pivots`,
            color: (i: number, rightEdgeT?: number) => {
              if (b.status !== "active") return null;
              const edge =
                rightEdgeT !== undefined
                  ? Math.min(pivotEdge, rightEdgeT)
                  : pivotEdge;
              return stripColor(trendValueAt(derivedTrend, b.t[i], edge));
            },
          });
        }
        if (hasMatch) {
          rows.unshift({
            label: "condition",
            color: (i: number) => {
              const share = b.match?.[i];
              if (share === null || share === undefined) return null;
              return share > 0 ? "#63c7a9" : "#253139";
            },
          });
        }
        return { type: "strips", t: b.t, starts: b.start, step, rows };
      }),
    });
  }

  for (let i = 0; i < continuous.length; i++) {
    const name = continuous[i];
    const layers: Layer[] = blocks.map(
      (b): Layer => ({
        type: "line",
        t: b.t,
        y: b.columns[name],
        color: ["#a1c7ff", "#edb569", "#a4d7b8"][i % 3],
        gap: step * 2,
      }),
    );
    const ref = referenceLines(name);
    if (ref) layers.unshift(ref);
    const hasDerivedPivots = Boolean(derivedPivots && name === derivedPivots);
    const hasRsiPivots =
      !hasDerivedPivots && pivotFrame > 0 && name === `rsi_${pivotFrame}`;
    if (hasDerivedPivots) {
      layers.push(
        ...pivotOverlayLayers(
          derivedPivotRecords,
          pivotEdge,
          symbolSpans,
          derivedProvisional,
        ),
      );
    } else if (hasRsiPivots) {
      layers.push(...pivotOverlayLayers(rsiPivots, pivotEdge, symbolSpans));
    }
    panes.push({
      id: name,
      title: name,
      weight: 1,
      layers,
      legend: hasDerivedPivots
        ? () => [
            {
              label: `pivots (${pivotSensitivity}×)`,
              value: "raw on-demand",
              color: "#c9a0ff",
            },
          ]
        : hasRsiPivots
          ? () => [
              {
                label: `pivots (${pivotFrame}m)`,
                value: "phase-avg RSI",
                color: "#c9a0ff",
              },
            ]
          : undefined,
    });
  }

  if (replayTradesData) {
    const eqBounds = replayRunBounds(
      sessions,
      replayTradesData.run_start,
      replayTradesData.run_end,
    );
    const eqPane = replayEquityPane(replayTradesData, eqBounds);
    if (eqPane) panes.push(eqPane);
  }

  const vlines: VLine[] = sessions.flatMap(
    ({ status, symbol, previous, pending, segments }) => {
      if (status !== "pre_roll" && status !== "post_roll") return [];
      const before = status === "pre_roll" ? (symbol ?? previous) : previous;
      const after = status === "pre_roll" ? pending : symbol;
      return [
        {
          t: segments[0][0],
          color: "#ffbd65",
          label: before && after ? `Roll ${before} → ${after}` : undefined,
          priority: 3,
        },
      ];
    },
  );
  for (const [t, name] of events) {
    vlines.push({
      t,
      color: "#89b7e866",
      dash: [3, 3],
      label: name,
      priority: 1,
    });
  }
  for (const ann of annotations) {
    vlines.push({
      t: ann.at,
      color:
        ann.polarity === "positive"
          ? "#70ceb1cc"
          : ann.polarity === "negative"
            ? "#f28972cc"
            : "#a1c7ffcc",
      dash: [2, 2],
      label: `#${ann.tag}`,
      priority: 2,
    });
  }
  if (pinned !== null) {
    vlines.push({
      t: pinned,
      color: "#a3dcca",
      label: "Pinned",
      priority: 4,
    });
  }
  vlines.sort(
    (a, b) =>
      a.t - b.t ||
      (b.priority ?? 0) - (a.priority ?? 0) ||
      (a.label ?? "").localeCompare(b.label ?? ""),
  );

  return {
    snap,
    snapStarts,
    snapStep: step,
    bands: [
      ...sessions
        .filter((s) => s.status !== "active")
        .flatMap((s) =>
          s.segments.map(([t0, t1]) => ({
            t0,
            t1,
            color: s.status === "abstain" ? "#878f991c" : "#ffae3825",
          })),
        ),
      ...matchBands,
    ],
    vlines,
    panes,
  };
}
export function Explorer({
  timeline,
  product,
  productPicker,
  navigation,
  initialHash,
  initialDrawer = null,
  onOpenUrl,
  annVersion,
  annWriteBusy,
  annWriteError,
  onClearWriteError,
  onReloadAnnotations,
  onAnnotationWrite,
  getPendingSaveId,
  markPendingSaveUnresolved,
  clearPendingSaveId,
  clearPendingSaveById,
  restorePendingSaves,
}: {
  timeline: Timeline;
  product: string;
  productPicker: ReactNode;
  navigation: ReactNode;
  initialHash?: URLSearchParams;
  initialDrawer?: "snapshot" | "casebook" | null;
  onOpenUrl: (
    explorerUrl: string,
    keepDrawer?: "snapshot" | "casebook" | null,
  ) => void;
  annVersion: number;
  annWriteBusy: boolean;
  annWriteError: string | null;
  onClearWriteError: () => void;
  onReloadAnnotations: () => void;
  onAnnotationWrite: <T>(fn: () => Promise<T>) => Promise<T>;
  getPendingSaveId: (draftKey: string) => string;
  markPendingSaveUnresolved: (draftKey: string) => void;
  clearPendingSaveId: (draftKey: string, force?: boolean) => void;
  clearPendingSaveById: (
    annotationId: string,
  ) => [string, { id: string; unresolved: boolean }][];
  restorePendingSaves: (
    entries: [string, { id: string; unresolved: boolean }][],
  ) => void;
}) {
  const chart = useRef<TimeChartHandle>(null);
  const sessions = timeline.sessions;
  const { axis, hash, initial } = useTimelineView(sessions, initialHash);
  const [view, setView] = useState<View>(initial);
  const initialSelection = useMemo(() => {
    const base = [
      ...new Set(
        (hash.has("c") ? (hash.get("c") ?? "") : "rsi_15,mom_60")
          .split(",")
          .filter((k) => k in timeline.features),
      ),
    ].slice(0, 24);
    const rawDpv = parseDerivedPivotSeries(hash.get("dpv"));
    let dpv: DerivedPivotSeries = rawDpv;
    if (rawDpv) {
      if (!(rawDpv in timeline.features)) {
        dpv = "";
      } else if (!base.includes(rawDpv)) {
        if (base.length < 24) {
          base.push(rawDpv);
        } else {
          dpv = "";
        }
      }
    }
    return { base, dpv };
  }, [hash, timeline.features]);
  const [selected, setSelected] = useState<string[]>(
    () => initialSelection.base,
  );
  const [cursor, setCursor] = useState<number | null>(null);
  const [rawPinned, setPinned] = useState<number | null>(() => {
    const v = Number(hash.get("at"));
    return Number.isFinite(v) && v > 0 ? Math.trunc(v) : null;
  });
  const [candle, setCandle] = useState(hash.get("candle") ?? "1m");
  const [manual, setManual] = useState(() => {
    const v = Number(hash.get("s"));
    return levels.includes(v) ? v : 0;
  });
  const [whereDraft, setWhereDraft] = useState(() => hash.get("w") ?? "");
  const [where, setWhere] = useState(() => hash.get("w") ?? "");
  const [findNonce, setFindNonce] = useState(0);
  const [showWhere, setShowWhere] = useState(() => Boolean(hash.get("w")));
  const [moveRun, setMoveRun] = useState(() => hash.get("opps") ?? "");
  const [everyStart, setEveryStart] = useState(() => hash.get("every") === "1");
  const [hoverMove, setHoverMove] = useState<number | null>(null);
  const [showEvents, setShowEvents] = useState(true);
  const [pivotFrame, setPivotFrame] = useState<PivotFrame>(() =>
    parsePivotFrame(hash.get("pv")),
  );
  const [pivotSensitivity, setPivotSensitivity] = useState<PivotSensitivity>(
    () => parsePivotSensitivity(hash.get("pvs")),
  );
  const [derivedPivots, setDerivedPivots] = useState<DerivedPivotSeries>(
    () => initialSelection.dpv,
  );
  const [replayRun, setReplayRun] = useState(() => hash.get("run") ?? "");
  const [replayNonce, setReplayNonce] = useState(1);
  const [runsNonce, setRunsNonce] = useState(0);
  const lastReplacedVersionRef = useRef<string | null>(null);
  const lastRunsSyncedVersionRef = useRef<string | null>(null);
  const [drawer, setDrawer] = useState<
    | { kind: "snapshot"; initial?: InspectResponse }
    | { kind: "casebook" }
    | null
  >(() =>
    initialDrawer === "casebook"
      ? { kind: "casebook" }
      : initialDrawer === "snapshot"
        ? { kind: "snapshot" }
        : null,
  );
  const [utcJump, setUtcJump] = useState("");
  const [flash, setFlash] = useState("");
  const stepSeqRef = useRef(0);
  const stepAbortRef = useRef<AbortController | null>(null);
  const copySeqRef = useRef(0);
  const copyAbortRef = useRef<AbortController | null>(null);
  const userNavigatingRef = useRef(false);
  const committedViewRef = useRef(initial);

  function cancelStep() {
    const hadPending = stepAbortRef.current !== null;
    stepSeqRef.current += 1;
    stepAbortRef.current?.abort();
    stepAbortRef.current = null;
    if (hadPending) setFlash("");
  }

  function cancelCopy() {
    const hadPending = copyAbortRef.current !== null;
    copySeqRef.current += 1;
    copyAbortRef.current?.abort();
    copyAbortRef.current = null;
    if (hadPending) setFlash("");
  }

  const copyCoordinator = useMemo<CopyCoordinator>(
    () => ({
      begin() {
        copySeqRef.current += 1;
        copyAbortRef.current?.abort();
        const controller = new AbortController();
        copyAbortRef.current = controller;
        const seq = copySeqRef.current;
        setFlash("");
        return {
          seq,
          controller,
          isCurrent: () =>
            seq === copySeqRef.current && !controller.signal.aborted,
        };
      },
      claim() {
        copySeqRef.current += 1;
        copyAbortRef.current?.abort();
        copyAbortRef.current = null;
        setFlash("");
        return copySeqRef.current;
      },
      cancel() {
        cancelCopy();
      },
      isCurrent(seq: number) {
        return seq === copySeqRef.current;
      },
    }),
    [],
  );

  useEffect(() => {
    cancelStep();
    setFlash("");
  }, [where, product]);

  useEffect(() => {
    cancelCopy();
    setFlash("");
  }, [product]);

  useEffect(() => {
    return () => {
      cancelStep();
      cancelCopy();
    };
  }, []);

  const step = effectiveStep(view, manual);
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
  if (where) {
    params.set("where", where);
    if (findNonce > 0) params.set("r", String(findNonce));
  }
  const result = useData<{ blocks: Block[]; condition?: string }>(
    "seconds/window?" + params,
  );
  const blocks = useMemo(() => result?.data?.blocks ?? [], [result]);

  const pivotEnd = axis.causalEnd(view.u1);
  const moveQuery = new URLSearchParams({
    product,
    start: String(start),
    end: String(pivotEnd),
    pins: JSON.stringify({ [product]: timeline.pins[product] }),
    every: everyStart ? "1" : "0",
  });
  if (moveRun && moveRun !== "1") moveQuery.set("run", moveRun);
  const moveResult = useData<OpportunityResponse>(
    moveRun ? "seconds/opportunities?" + moveQuery : null,
  );
  const selectedMoveRun = moveResult?.data?.run;
  useEffect(() => {
    if (moveRun === "1" && selectedMoveRun) setMoveRun(selectedMoveRun);
  }, [moveRun, selectedMoveRun]);
  const moveLines = useMemo(
    () => opportunityLines(moveResult?.data?.markers ?? []),
    [moveResult],
  );
  const eventsResult = useData<EventsResponse>(
    showEvents
      ? "seconds/events?" +
          new URLSearchParams({
            product,
            start: String(start),
            end: String(end),
            limit: "80",
            pins: JSON.stringify(timeline.pins),
          })
      : null,
  );
  const events = useMemo(
    () => (showEvents ? (eventsResult?.data?.events ?? []) : []),
    [showEvents, eventsResult],
  );

  const annResult = useData<{ annotations: Annotation[] }>(
    "seconds/annotations?" +
      new URLSearchParams({ product, v: String(annVersion) }),
  );
  const annotations = useMemo(
    () => annResult?.data?.annotations ?? [],
    [annResult],
  );

  const findResult = useData<FindResponse>(
    where
      ? "seconds/find?" +
          new URLSearchParams({
            product,
            where,
            pins: JSON.stringify(timeline.pins),
            limit: "1",
            r: String(findNonce),
          })
      : null,
  );

  const symbolSpans = useMemo(() => buildSymbolSpans(sessions), [sessions]);
  const pinned = rawPinned !== null && rawPinned <= pivotEnd ? rawPinned : null;

  useEffect(() => {
    if (rawPinned !== null && rawPinned > pivotEnd) {
      setPinned(null);
    }
  }, [rawPinned, pivotEnd]);

  const pricePivotsQuery = useMemo(() => {
    if (!pivotFrame || pivotEnd <= start) return null;
    const q = new URLSearchParams({
      product,
      start: String(start),
      end: String(pivotEnd),
      frame: String(pivotFrame),
      series: "price",
      limit: "400",
      pins: JSON.stringify(timeline.pins),
    });
    if (pivotSensitivity !== 1) q.set("sensitivity", String(pivotSensitivity));
    return "seconds/pivots?" + q;
  }, [pivotFrame, pivotEnd, start, product, timeline.pins, pivotSensitivity]);
  const pricePivotsResult = useData<PivotsResponse>(pricePivotsQuery);
  const pricePivots = useMemo(
    () => (pivotFrame ? (pricePivotsResult?.data?.pivots ?? []) : []),
    [pivotFrame, pricePivotsResult],
  );
  const priceProvisional = pivotFrame
    ? (pricePivotsResult?.data?.provisional ?? null)
    : null;

  const wantsRsiPivots =
    pivotFrame > 0 &&
    selected.includes(`rsi_${pivotFrame}`) &&
    derivedPivots !== `rsi_${pivotFrame}`;
  const rsiPivotsResult = useData<PivotsResponse>(
    wantsRsiPivots && pivotEnd > start
      ? "seconds/pivots?" +
          new URLSearchParams({
            product,
            start: String(start),
            end: String(pivotEnd),
            frame: String(pivotFrame),
            series: "rsi",
            limit: "400",
            pins: JSON.stringify(timeline.pins),
          })
      : null,
  );
  const rsiPivots = useMemo(
    () => (wantsRsiPivots ? (rsiPivotsResult?.data?.pivots ?? []) : []),
    [wantsRsiPivots, rsiPivotsResult],
  );

  const derivedPivotsQuery = useMemo(() => {
    if (!derivedPivots || pivotEnd <= start) return null;
    const q = new URLSearchParams({
      product,
      start: String(start),
      end: String(pivotEnd),
      frame: String(pivotFrame || 15),
      series: derivedPivots,
      sensitivity: String(pivotSensitivity),
      limit: "400",
      pins: JSON.stringify(timeline.pins),
    });
    return "seconds/pivots?" + q;
  }, [
    derivedPivots,
    pivotEnd,
    start,
    product,
    pivotFrame,
    pivotSensitivity,
    timeline.pins,
  ]);
  const derivedPivotsResult = useData<PivotsResponse>(derivedPivotsQuery);
  const derivedPivotRecords = useMemo(
    () => (derivedPivots ? (derivedPivotsResult?.data?.pivots ?? []) : []),
    [derivedPivots, derivedPivotsResult],
  );
  const derivedProvisional = derivedPivots
    ? (derivedPivotsResult?.data?.provisional ?? null)
    : null;
  const derivedTrend = derivedPivots
    ? (derivedPivotsResult?.data?.trend ?? null)
    : null;
  const derivedAvailable = Boolean(
    derivedPivots && derivedPivotsResult?.data?.available,
  );

  const runsQuery = useMemo(() => {
    const q = new URLSearchParams({ product });
    if (runsNonce > 0) q.set("r", String(runsNonce));
    return "seconds/runs?" + q;
  }, [product, runsNonce]);
  const runsResult = useData<ReplayRunsResponse>(runsQuery);
  const runs = useMemo(() => runsResult?.data?.runs ?? [], [runsResult]);

  const replayMetaQuery = useMemo(() => {
    if (!replayRun) return null;
    const q = new URLSearchParams({
      run: replayRun,
      meta: "1",
      r: String(replayNonce),
    });
    return "seconds/trades?" + q;
  }, [replayRun, replayNonce]);
  const replayMetaResult = useData<ReplayTradesResponse>(replayMetaQuery);
  const replayMeta = replayRun ? (replayMetaResult?.data ?? null) : null;
  const replayMetaError = replayRun ? (replayMetaResult?.error ?? null) : null;
  const replayMetaCompatible =
    replayMeta !== null &&
    isReplayCompatible(replayMeta, product, timeline.pins);
  const replayMismatch = replayMeta !== null && !replayMetaCompatible;

  const replayWindowQuery = useMemo(() => {
    if (!replayRun || !replayMetaCompatible) return null;
    const q = new URLSearchParams({
      run: replayRun,
      start: String(start),
      end: String(end),
      limit: "500",
      meta: "0",
      r: String(replayNonce),
    });
    return "seconds/trades?" + q;
  }, [replayRun, replayMetaCompatible, start, end, replayNonce]);
  const replayWindowResult = useData<ReplayTradesResponse>(replayWindowQuery);
  const replayWindow =
    replayRun && replayMetaCompatible
      ? (replayWindowResult?.data ?? null)
      : null;
  const replayWindowError =
    replayRun && replayMetaCompatible
      ? (replayWindowResult?.error ?? null)
      : null;
  const replayWindowMatches =
    replayWindow !== null &&
    isReplayCompatible(replayWindow, product, timeline.pins) &&
    Boolean(replayMeta?.version && replayWindow.version === replayMeta.version);
  const replayVersionChanged =
    replayWindow !== null &&
    Boolean(
      replayMeta?.version &&
        replayWindow.version &&
        replayWindow.version !== replayMeta.version,
    );

  const replayVersionPair =
    replayVersionChanged && replayMeta?.version && replayWindow?.version
      ? `${replayMeta.version}:${replayWindow.version}`
      : null;

  useEffect(() => {
    if (
      replayVersionPair &&
      lastReplacedVersionRef.current !== replayVersionPair
    ) {
      lastReplacedVersionRef.current = replayVersionPair;
      setReplayNonce((n) => n + 1);
      setRunsNonce((n) => n + 1);
    }
  }, [replayVersionPair]);

  const runsLoaded = Boolean(runsResult?.data && !runsResult.error);
  const selectedRunSummary = replayRun
    ? (runs.find((r) => r.id === replayRun) ?? null)
    : null;
  const catalogMatches = Boolean(
    runsLoaded &&
      selectedRunSummary?.version &&
      replayMeta?.version &&
      selectedRunSummary.version === replayMeta.version,
  );
  const catalogSyncKey =
    runsLoaded && replayMeta?.version
      ? selectedRunSummary?.version
        ? selectedRunSummary.version !== replayMeta.version
          ? `${selectedRunSummary.version}:${replayMeta.version}`
          : null
        : replayMeta.product === product
          ? `missing:${replayMeta.version}`
          : null
      : null;
  useEffect(() => {
    if (catalogSyncKey && lastRunsSyncedVersionRef.current !== catalogSyncKey) {
      lastRunsSyncedVersionRef.current = catalogSyncKey;
      setReplayNonce((n) => n + 1);
      setRunsNonce((n) => n + 1);
    }
  }, [catalogSyncKey]);

  const replayActive =
    replayMetaCompatible &&
    !replayMetaError &&
    !replayWindowError &&
    !runsResult?.error &&
    replayWindowMatches &&
    catalogMatches;

  const replaySyncStalled = Boolean(
    (replayVersionPair &&
      lastReplacedVersionRef.current === replayVersionPair) ||
      (catalogSyncKey && lastRunsSyncedVersionRef.current === catalogSyncKey),
  );

  useEffect(() => {
    if (replayActive) {
      lastReplacedVersionRef.current = null;
      lastRunsSyncedVersionRef.current = null;
    }
  }, [replayActive]);
  const replayTrades = useMemo(
    () => (replayActive && replayWindow ? replayWindow.trades : []),
    [replayActive, replayWindow],
  );
  const activeReplayEquity = replayActive ? replayMeta : null;

  const model = useMemo(
    () =>
      content(
        blocks,
        selected,
        timeline,
        step,
        pivotEnd,
        sessions,
        symbolSpans,
        pinned,
        events,
        annotations,
        where,
        pivotFrame,
        pivotSensitivity,
        derivedPivots,
        pricePivots,
        priceProvisional,
        rsiPivots,
        derivedPivotRecords,
        derivedProvisional,
        derivedTrend,
        derivedAvailable,
        replayTrades,
        activeReplayEquity,
        moveLines,
      ),
    [
      blocks,
      selected,
      timeline,
      step,
      pivotEnd,
      sessions,
      symbolSpans,
      pinned,
      events,
      annotations,
      where,
      pivotFrame,
      pivotSensitivity,
      derivedPivots,
      pricePivots,
      priceProvisional,
      rsiPivots,
      derivedPivotRecords,
      derivedProvisional,
      derivedTrend,
      derivedAvailable,
      replayTrades,
      activeReplayEquity,
      moveLines,
    ],
  );
  useLayoutEffect(() => {
    chart.current?.setView(initial);
    const next = chart.current ? chart.current.getView() : initial;
    committedViewRef.current = next;
    userNavigatingRef.current = false;
    setView(next);
  }, [initial]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        cancelStep();
        cancelCopy();
        setFlash("");
        setPinned(null);
        setDrawer(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useLocation({
    opportunityRun: moveResult?.data?.run ?? moveRun,
    everyStart,
    product,
    start,
    end: pivotEnd,
    selected,
    candle,
    step: manual,
    pinned,
    where,
    pivots: pivotFrame,
    pivotSensitivity,
    derivedPivots,
    run: replayRun,
    pins: timeline.pins,
  });

  const pinnedQuery = useMemo(() => {
    if (pinned === null) return null;
    const q = new URLSearchParams({
      product,
      at: String(pinned),
      candle,
      columns: [...selected].sort().join(","),
      pins: JSON.stringify(timeline.pins),
    });
    if (where) {
      q.set("where", where);
      if (findNonce > 0) q.set("r", String(findNonce));
    }
    return "seconds/point?" + q;
  }, [pinned, product, candle, selected, timeline.pins, where, findNonce]);
  const pinnedResult = useData<{ point: ExactPoint | null }>(pinnedQuery);
  const exactPinned = pinnedResult?.data?.point;

  const lookup = useMemo(
    () => blocks.flatMap((b) => b.t.map((_, i) => ({ b, i }))),
    [blocks],
  );
  const lastVisibleT = useMemo(() => {
    for (let i = blocks.length - 1; i >= 0; i--) {
      const ts = blocks[i].t;
      for (let j = ts.length - 1; j >= 0; j--) {
        if (ts[j] <= pivotEnd) return ts[j];
      }
    }
    return null;
  }, [blocks, pivotEnd]);
  const hoverCandidate =
    pinned === null && cursor !== null ? lookup[cursor] : undefined;
  const hoverPoint =
    hoverCandidate && hoverCandidate.b.t[hoverCandidate.i] <= pivotEnd
      ? hoverCandidate
      : undefined;

  const toggle = (name: string) => {
    if (selected.includes(name)) {
      setSelected((s) => s.filter((k) => k !== name));
      if (derivedPivots === name) {
        setDerivedPivots("");
      }
    } else if (selected.length < 24) {
      setSelected((s) => [...s, name]);
    }
  };

  function selectDerivedPivots(next: DerivedPivotSeries) {
    if (!next) {
      setFlash("");
      setDerivedPivots("");
      return;
    }
    if (!(next in timeline.features)) {
      setFlash(`${next} unavailable on this dataset revision.`);
      return;
    }
    if (!selected.includes(next)) {
      if (selected.length >= 24) {
        setFlash(
          `Remove an input before enabling ${next} pivots (24-input limit).`,
        );
        return;
      }
      setSelected((s) => (s.includes(next) ? s : [...s, next]));
    }
    setFlash("");
    setDerivedPivots(next);
  }

  function liveCutoff() {
    const liveView =
      userNavigatingRef.current && chart.current
        ? chart.current.getView()
        : committedViewRef.current;
    const liveStart = Math.floor(axis.toT(liveView.u0));
    const liveEnd = axis.causalEnd(liveView.u1);
    const liveStep = effectiveStep(liveView, manual);
    const livePinned =
      rawPinned !== null && rawPinned <= liveEnd ? rawPinned : null;
    return {
      start: liveStart,
      end: liveEnd,
      step: liveStep,
      pinned: livePinned,
      lastVisibleT: liveEnd > liveStart ? liveEnd : null,
    };
  }

  function move(day: string) {
    cancelStep();
    setFlash("");
    const session = sessions.find((s) => s.day === day);
    if (!session) return;
    userNavigatingRef.current = false;
    const nextView = sessionOpenView(axis, session);
    committedViewRef.current = nextView;
    chart.current?.setView(nextView, true);
    setView(nextView);
  }

  function jumpToTimestamp(target: number, halfSpan = 900) {
    userNavigatingRef.current = false;
    const u = axis.toU(target);
    const nextView = {
      u0: Math.max(0, u - halfSpan),
      u1: Math.min(axis.total, u + halfSpan),
    };
    committedViewRef.current = nextView;
    chart.current?.setView(nextView, true);
    setView(nextView);
    setPinned(target);
  }

  async function submitUtcJump() {
    cancelStep();
    const parsed = parseUtcInput(utcJump);
    if (parsed === null) {
      setFlash("Use UTC format like 2021-11-24 15:00:00");
      return;
    }
    const reqId = ++stepSeqRef.current;
    const controller = new AbortController();
    stepAbortRef.current = controller;
    setFlash("Resolving timestamp…");
    try {
      const q = new URLSearchParams({
        product,
        at: String(parsed),
        candle,
        columns: "",
        pins: JSON.stringify(timeline.pins),
        snap: "nearest",
      });
      const data = await api<{ point: ExactPoint | null }>(
        "seconds/point?" + q,
        { signal: controller.signal },
      );
      if (reqId !== stepSeqRef.current || controller.signal.aborted) return;
      if (!data.point) {
        setFlash("No completed decision second found for that timestamp.");
        return;
      }
      jumpToTimestamp(data.point.t);
      setFlash(
        data.point.snapped
          ? `Snapped to ${data.point.t_utc}`
          : `Pinned ${data.point.t_utc}`,
      );
    } catch (err) {
      if (controller.signal.aborted || reqId !== stepSeqRef.current) return;
      setFlash(String(err));
    }
  }

  async function quickCopyForAi() {
    const handle = copyCoordinator.begin();
    const live = liveCutoff();
    setFlash("Building snapshot…");
    try {
      const q = buildInspectQuery({
        product,
        start: live.start,
        end: live.end,
        step: live.step,
        candle,
        selected,
        pinned: live.pinned,
        where,
        pivots: pivotFrame,
        pivotSensitivity,
        derivedPivots,
        run: replayRun,
        pins: timeline.pins,
      });
      const data = await api<InspectResponse>("seconds/inspect?" + q, {
        signal: handle.controller.signal,
      });
      if (!handle.isCurrent()) return;
      try {
        await navigator.clipboard.writeText(data.markdown);
        if (!handle.isCurrent()) return;
        setFlash("Copied AI snapshot!");
      } catch {
        if (!handle.isCurrent()) return;
        setDrawer({ kind: "snapshot", initial: data });
        setFlash("Opened snapshot drawer to copy.");
      }
    } catch (err) {
      if (!handle.isCurrent()) return;
      setFlash(String(err));
    } finally {
      if (copyAbortRef.current === handle.controller) {
        copyAbortRef.current = null;
      }
    }
  }

  async function stepMatch(direction: "next" | "prev") {
    if (!where) return;
    stepAbortRef.current?.abort();
    const controller = new AbortController();
    stepAbortRef.current = controller;
    const reqId = ++stepSeqRef.current;
    const live = liveCutoff();
    const anchor =
      live.pinned ?? (direction === "next" ? live.end : live.start);
    const q = new URLSearchParams({
      product,
      where,
      pins: JSON.stringify(timeline.pins),
      limit: "1",
      step_only: "1",
      [direction === "next" ? "after" : "before"]: String(anchor),
    });
    try {
      const data = await api<FindResponse>("seconds/find?" + q, {
        signal: controller.signal,
      });
      if (reqId !== stepSeqRef.current || controller.signal.aborted) return;
      const hit = direction === "next" ? data.next : data.prev;
      if (!hit) {
        setFlash(`No ${direction} match for condition.`);
        return;
      }
      setFlash("");
      jumpToTimestamp(hit.start, Math.max(450, hit.length_seconds));
    } catch (err) {
      if (controller.signal.aborted || reqId !== stepSeqRef.current) return;
      setFlash(String(err));
    }
  }

  function jumpToAnnotation(ann: Annotation) {
    cancelStep();
    cancelCopy();
    onOpenUrl(ann.explorer_url, "casebook");
  }

  function openReplayOnRunPins() {
    if (!replayMeta) return;
    cancelStep();
    cancelCopy();
    const sameProduct = replayMeta.product === product;
    const nextPins = sameProduct
      ? { ...timeline.pins, ...replayMeta.pins }
      : replayMeta.pins;
    const q = new URLSearchParams({
      p: replayMeta.product,
      pins: JSON.stringify(nextPins),
      run: replayRun,
    });
    if (sameProduct) {
      const live = liveCutoff();
      q.set("a", String(live.start));
      q.set("b", String(live.end));
      q.set("c", selected.join(","));
      if (candle) q.set("candle", candle);
      if (manual > 0) q.set("s", String(manual));
      if (live.pinned !== null) q.set("at", String(live.pinned));
      if (where) q.set("w", where);
      if (pivotFrame) q.set("pv", String(pivotFrame));
      if ((pivotFrame || derivedPivots) && pivotSensitivity !== 1) {
        q.set("pvs", String(pivotSensitivity));
      }
      if (derivedPivots) q.set("dpv", derivedPivots);
    }
    onOpenUrl("/signals/#" + q.toString(), null);
  }

  function stepTrade(direction: "prev" | "next") {
    cancelStep();
    if (!replayActive || !replayMeta) return;
    const entries = replayMeta.trade_entry_t;
    const exits = replayMeta.trade_exit_t;
    const symbols = replayMeta.trade_symbols;
    if (!entries.length) {
      setFlash("No closed trades in replay run.");
      return;
    }
    let idx = -1;
    const live = liveCutoff();
    if (direction === "next") {
      const anchor = live.pinned !== null ? live.pinned : live.start - 1;
      for (let i = 0; i < entries.length; i++) {
        if (entries[i] > anchor) {
          idx = i;
          break;
        }
      }
    } else {
      const anchor = live.pinned !== null ? live.pinned : live.end + 1;
      for (let i = entries.length - 1; i >= 0; i--) {
        if (entries[i] < anchor) {
          idx = i;
          break;
        }
      }
    }
    if (idx < 0) {
      setFlash(
        `No ${direction === "next" ? "next" : "previous"} trade in replay run.`,
      );
      return;
    }
    userNavigatingRef.current = false;
    const entryT = entries[idx];
    const exitT = exits[idx] ?? entryT;
    const dur = Math.max(60, exitT - entryT);
    const pad = Math.min(3600, Math.max(300, Math.round(dur * 1.5)));
    const u0 = Math.max(0, axis.toU(entryT) - pad);
    const u1 = Math.min(axis.total, axis.toU(exitT) + pad);
    const nextView = { u0, u1: Math.max(u0 + 10, u1) };
    committedViewRef.current = nextView;
    chart.current?.setView(nextView, true);
    setView(nextView);
    setPinned(entryT);
    const sym = symbols?.[idx] ?? null;
    const rollExit = Boolean(sym && !symbolMatchesAt(symbolSpans, exitT, sym));
    setFlash(
      `Trade ${idx + 1} of ${entries.length}${sym ? ` · ${sym}` : ""}${rollExit ? " (roll exit)" : ""}`,
    );
  }

  const pivotError =
    (pivotFrame > 0
      ? (pricePivotsResult?.error ?? rsiPivotsResult?.error ?? null)
      : null) ?? (derivedPivots ? (derivedPivotsResult?.error ?? null) : null);
  const pivotHint =
    pivotFrame > 0 || derivedPivots
      ? (pivotError ??
        (pivotFrame > 0 &&
        pricePivotsResult?.data &&
        !pricePivotsResult.data.available
          ? "Pivots unavailable on this dataset revision"
          : derivedPivots &&
              derivedPivotsResult?.data &&
              !derivedPivotsResult.data.available
            ? `${derivedPivots} unavailable on this dataset revision`
            : pricePivotsResult?.data?.truncated ||
                rsiPivotsResult?.data?.truncated ||
                derivedPivotsResult?.data?.truncated
              ? "Pivots capped at 400 (zoom in)"
              : null))
      : null;

  const replayFetchError = replayRun
    ? (replayMetaError ?? replayWindowError ?? null)
    : null;
  const replayError = replayFetchError ?? runsResult?.error ?? null;
  const replayHint = replayError
    ? replayError
    : replayRun
      ? replaySyncStalled
        ? selectedRunSummary
          ? "Replay catalog and ledger versions disagree"
          : "Replay run missing from catalog"
        : replayVersionChanged || Boolean(catalogSyncKey)
          ? "Replay run changed on disk; refreshing…"
          : replayMismatch && replayMeta
            ? replayMeta.product !== product
              ? `Replay targets ${replayMeta.product}, not ${product}`
              : "Replay uses different dataset pins"
            : replayActive && replayWindow?.truncated
              ? `Showing 500 of ${replayWindow.total_trades} trades (zoom in)`
              : replayActive && replayMeta?.trade_entry_t.length === 0
                ? "0 closed trades in run"
                : null
      : null;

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
      {pinned !== null ? (
        <>
          <div className="readout-head">
            <strong>
              {exactPinned
                ? `${format(exactPinned.t, "full")} · ${exactPinned.symbol ?? "No contract"}`
                : format(pinned, "full")}
            </strong>
            <button
              type="button"
              className="readout-chip"
              onClick={() => {
                cancelStep();
                setFlash("");
                setPinned(null);
              }}
            >
              Pinned ×
            </button>
          </div>
          {pinnedResult?.error ? (
            <span role="alert">{pinnedResult.error}</span>
          ) : !pinnedResult ? (
            <span>Loading pinned second…</span>
          ) : exactPinned ? (
            <>
              <span>{exactDecisionStatus(exactPinned)}</span>
              {exactPinned.candle_ohlc && (
                <small className="readout-ohlc">
                  O {exactPinned.candle_ohlc[0]} · H{" "}
                  {exactPinned.candle_ohlc[1]} · L {exactPinned.candle_ohlc[2]}{" "}
                  · C {exactPinned.candle_ohlc[3]}
                </small>
              )}
              {exactPinned.raw_ohlcv && candle !== "display" && (
                <small className="readout-ohlc">
                  1s O {exactPinned.raw_ohlcv.open} · H{" "}
                  {exactPinned.raw_ohlcv.high} · L {exactPinned.raw_ohlcv.low} ·
                  C {exactPinned.raw_ohlcv.close} · V{" "}
                  {exactPinned.raw_ohlcv.volume}
                </small>
              )}
              {exactPinned.where_defined !== null &&
                exactPinned.where_defined !== undefined && (
                  <small>
                    Condition:{" "}
                    {!exactPinned.where_defined
                      ? "unevaluable"
                      : exactPinned.where_match
                        ? "matched"
                        : "not matched"}
                  </small>
                )}
              {selected.map((k) => {
                const rawVal = exactPinned.values[k];
                const value =
                  rawVal !== null && rawVal !== undefined
                    ? rawVal.toFixed(4)
                    : undefined;
                const unavailable = value === undefined;
                const detail = warmupDetail(exactPinned.session_warmup?.[k]);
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
            <span>No completed decision second at this timestamp.</span>
          )}
        </>
      ) : hoverPoint ? (
        <>
          <div className="readout-head">
            <strong>
              {format(hoverPoint.b.t[hoverPoint.i], "full")} ·{" "}
              {hoverPoint.b.symbol ?? "No contract"}
            </strong>
          </div>
          <span>{decisionStatus(hoverPoint.b, hoverPoint.i)}</span>
          {hoverPoint.b.ohlc[hoverPoint.i]?.[3] !== null && (
            <small className="readout-ohlc">
              O {hoverPoint.b.ohlc[hoverPoint.i][0]} · H{" "}
              {hoverPoint.b.ohlc[hoverPoint.i][1]} · L{" "}
              {hoverPoint.b.ohlc[hoverPoint.i][2]} · C{" "}
              {hoverPoint.b.ohlc[hoverPoint.i][3]}
            </small>
          )}
          {selected.map((k) => {
            const value = hoverPoint.b.columns[k][hoverPoint.i]?.toFixed(4);
            const unavailable = value === undefined;
            const detail = warmupDetail(hoverPoint.b.session_warmup?.[k]);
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
        "Hover over a candle to inspect values, or click to pin a decision second for AI inspection."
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
            <select
              value={candle}
              onChange={(e) => {
                setFlash("");
                setCandle(e.target.value);
              }}
            >
              <option value="display">Display OHLC</option>
              <option value="1m">Rolling 1m @ 1s</option>
              <option value="1h">Rolling 1h @ 1s</option>
            </select>
          </label>
          <label>
            Display{" "}
            <select
              value={manual}
              onChange={(e) => {
                setFlash("");
                setManual(Number(e.target.value));
              }}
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
          <form
            className="utc-jump"
            onSubmit={(e) => {
              e.preventDefault();
              void submitUtcJump();
            }}
          >
            <input
              aria-label="Jump to UTC timestamp"
              placeholder="Jump UTC (YYYY-MM-DD HH:MM:SS)"
              value={utcJump}
              onChange={(e) => setUtcJump(e.target.value)}
            />
          </form>
          <label className="control-toggle">
            <input
              type="checkbox"
              checked={Boolean(moveRun)}
              onChange={(e) => {
                setMoveRun(e.target.checked ? "1" : "");
                setHoverMove(null);
              }}
            />
            <span>Opportunities</span>
          </label>
          <label className="control-toggle">
            <input
              type="checkbox"
              checked={showEvents}
              onChange={(e) => setShowEvents(e.target.checked)}
            />
            <span>Events</span>
          </label>
          <label>
            Pivots{" "}
            <select
              aria-label="Pivot overlay"
              value={pivotFrame}
              onChange={(e) => {
                setFlash("");
                setPivotFrame(parsePivotFrame(e.target.value));
              }}
            >
              <option value={0}>Off</option>
              <option value={1}>1m</option>
              <option value={15}>15m</option>
              <option value={60}>60m</option>
            </select>
          </label>
          {(pivotFrame > 0 || Boolean(derivedPivots)) && (
            <label>
              Speed{" "}
              <select
                aria-label="Pivot sensitivity"
                className="pivot-speed-select"
                value={String(pivotSensitivity)}
                onChange={(e) => {
                  setFlash("");
                  setPivotSensitivity(parsePivotSensitivity(e.target.value));
                }}
              >
                <option value="0.25">0.25× Fast</option>
                <option value="0.35">0.35×</option>
                <option value="0.5">0.5×</option>
                <option value="0.75">0.75×</option>
                <option value="1">1.0× Std</option>
              </select>
            </label>
          )}
          <label>
            Derived pivots{" "}
            <select
              aria-label="Derived pivots"
              className="derived-pivot-select"
              value={derivedPivots}
              onChange={(e) =>
                selectDerivedPivots(parseDerivedPivotSeries(e.target.value))
              }
            >
              <option value="">Off</option>
              <option value="rsi_60">RSI 60 (raw)</option>
              <option value="mom_60">Mom 60 (raw)</option>
            </select>
          </label>
          <label>
            Replay{" "}
            <select
              aria-label="Replay run"
              className="replay-select"
              value={replayRun}
              onChange={(e) => {
                setFlash("");
                lastReplacedVersionRef.current = null;
                lastRunsSyncedVersionRef.current = null;
                setReplayNonce((n) => n + 1);
                setReplayRun(e.target.value);
              }}
            >
              <option value="">Off</option>
              {replayRun && !runs.some((r) => r.id === replayRun) && (
                <option value={replayRun}>{replayRun.slice(0, 10)}</option>
              )}
              {runs.map((r) => (
                <option key={r.id} value={r.id}>
                  {formatRunOption(
                    r,
                    isReplayCompatible(r, product, timeline.pins),
                  )}
                </option>
              ))}
            </select>
          </label>
          {replayRun && replayActive && (
            <span className="trade-nav">
              <button
                type="button"
                onClick={() => stepTrade("prev")}
                disabled={!replayMeta?.trade_entry_t.length}
              >
                ◀ Trade
              </button>
              <button
                type="button"
                onClick={() => stepTrade("next")}
                disabled={!replayMeta?.trade_entry_t.length}
              >
                Trade ▶
              </button>
            </span>
          )}
          {replayRun &&
            replayMismatch &&
            !catalogSyncKey &&
            !replaySyncStalled && (
              <button
                type="button"
                className="overlay-action"
                onClick={openReplayOnRunPins}
              >
                Open on run pins
              </button>
            )}
          {(replayError || replaySyncStalled) && (
            <button
              type="button"
              className="overlay-action"
              onClick={() => {
                lastReplacedVersionRef.current = null;
                lastRunsSyncedVersionRef.current = null;
                if (replayRun) setReplayNonce((n) => n + 1);
                setRunsNonce((n) => n + 1);
              }}
            >
              Retry replay
            </button>
          )}
          <button
            type="button"
            aria-pressed={showWhere}
            onClick={() => setShowWhere((v) => !v)}
          >
            Find where
          </button>
          <button type="button" onClick={() => void quickCopyForAi()}>
            Copy for AI
          </button>
          <button
            type="button"
            aria-pressed={drawer?.kind === "snapshot"}
            onClick={() => {
              cancelCopy();
              setDrawer((d) =>
                d?.kind === "snapshot" ? null : { kind: "snapshot" },
              );
            }}
          >
            Snapshot
          </button>
          <button
            type="button"
            aria-pressed={drawer?.kind === "casebook"}
            onClick={() => {
              cancelCopy();
              setDrawer((d) =>
                d?.kind === "casebook" ? null : { kind: "casebook" },
              );
            }}
          >
            Tags ({annResult?.error ? "!" : annotations.length})
          </button>
          {pivotHint && (
            <span
              className="overlay-hint"
              role={pivotError ? "alert" : "status"}
            >
              {pivotHint}
            </span>
          )}
          {replayHint && (
            <span
              className="overlay-hint"
              role={replayError ? "alert" : "status"}
            >
              {replayHint}
            </span>
          )}
          {flash && (
            <span className="control-flash" role="status">
              {flash}
            </span>
          )}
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
      {moveRun && (
        <OpportunityBar
          result={moveResult}
          every={everyStart}
          onEvery={setEveryStart}
          onRun={setMoveRun}
          active={hoverMove ?? pinned}
          onPin={(t) => {
            if (t > liveCutoff().end) return;
            cancelStep();
            setFlash("");
            setPinned(t);
          }}
        />
      )}
      {showWhere && (
        <form
          className="where-bar"
          onSubmit={(e) => {
            e.preventDefault();
            setWhere(whereDraft.trim());
            setFindNonce((n) => n + 1);
          }}
        >
          <input
            aria-label="Condition clauses"
            placeholder="e.g. rsi_low_class_15 = 1; price_low_class_15 = -1; rsi_15 < 45"
            value={whereDraft}
            onChange={(e) => setWhereDraft(e.target.value)}
          />
          <button type="submit">Apply</button>
          {where && (
            <>
              <button type="button" onClick={() => void stepMatch("prev")}>
                ◀ Prev
              </button>
              <button type="button" onClick={() => void stepMatch("next")}>
                Next ▶
              </button>
              <button
                type="button"
                onClick={() => {
                  setWhere("");
                  setWhereDraft("");
                }}
              >
                Clear
              </button>
              <span className="where-stats">
                {findResult?.error
                  ? findResult.error
                  : findResult?.data
                    ? `${findResult.data.total_stretches} stretches · ${findResult.data.matched_dates} dates`
                    : "Searching…"}
              </span>
            </>
          )}
        </form>
      )}
      {drawer?.kind === "snapshot" && (
        <SnapshotDrawer
          product={product}
          start={start}
          end={pivotEnd}
          step={step}
          candle={candle}
          selected={selected}
          pinned={pinned}
          where={where}
          pivots={pivotFrame}
          pivotSensitivity={pivotSensitivity}
          derivedPivots={derivedPivots}
          run={replayRun}
          pins={timeline.pins}
          getLiveBounds={liveCutoff}
          initialSnapshot={drawer.initial}
          copyCoordinator={copyCoordinator}
          onClose={() => {
            cancelCopy();
            setDrawer(null);
          }}
        />
      )}
      {drawer?.kind === "casebook" && (
        <CasebookDrawer
          product={product}
          start={start}
          end={pivotEnd}
          step={step}
          candle={candle}
          selected={selected}
          pinned={pinned}
          lastVisibleT={lastVisibleT}
          where={where}
          pivots={pivotFrame}
          pivotSensitivity={pivotSensitivity}
          derivedPivots={derivedPivots}
          run={replayRun}
          pins={timeline.pins}
          getLiveBounds={liveCutoff}
          annotations={annotations}
          annotationsError={annResult?.error}
          annotationsLoading={!annResult}
          annVersion={annVersion}
          writeBusy={annWriteBusy}
          writeError={annWriteError}
          onClearWriteError={onClearWriteError}
          onReloadAnnotations={onReloadAnnotations}
          onAnnotationWrite={onAnnotationWrite}
          getPendingSaveId={getPendingSaveId}
          markPendingSaveUnresolved={markPendingSaveUnresolved}
          clearPendingSaveId={clearPendingSaveId}
          clearPendingSaveById={clearPendingSaveById}
          restorePendingSaves={restorePendingSaves}
          copyCoordinator={copyCoordinator}
          onJump={jumpToAnnotation}
          onApplyWhere={(cond) => {
            cancelStep();
            cancelCopy();
            setFlash("");
            setWhereDraft(cond);
            setWhere(cond);
            setFindNonce((n) => n + 1);
            setShowWhere(true);
            setDrawer(null);
          }}
          onClose={() => {
            cancelCopy();
            setDrawer(null);
          }}
        />
      )}
      <div
        className="plot"
        onPointerDownCapture={(e) => {
          if (e.shiftKey && e.button === 0) {
            cancelStep();
            setFlash("");
          }
        }}
      >
        <TimeChart
          ref={chart}
          axis={axis}
          content={model}
          minSpan={10}
          formatTime={format}
          onNavigate={() => {
            userNavigatingRef.current = true;
            cancelStep();
            setFlash("");
          }}
          onView={(v, settled) => {
            if (!settled) {
              userNavigatingRef.current = true;
              cancelStep();
              setFlash("");
            }
            if (settled) {
              userNavigatingRef.current = false;
              committedViewRef.current = v;
              setView(v);
            }
          }}
          onCursor={(c) => {
            setCursor(c?.index ?? null);
            setHoverMove(opportunityHit(c));
          }}
          onClick={(c) => {
            const clicked = c?.index == null ? undefined : lookup[c.index];
            const ts = opportunityHit(c) ?? (clicked && clicked.b.t[clicked.i]);
            if (ts == null) return;
            const liveEnd = liveCutoff().end;
            if (ts > liveEnd) return;
            cancelStep();
            setFlash("");
            setPinned((prev) => (prev === ts ? null : ts));
          }}
          label="One-second decision chart"
        />
      </div>
    </ChartLayout>
  );
}
