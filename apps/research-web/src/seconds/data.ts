import { useEffect, useMemo, useState } from "react";
import { TradingAxis, type View } from "@lib/research-charts";
import { api } from "@/api";

export type Pins = Record<string, string>;
export type Feature = {
  description: string;
  readiness: string;
  unit: string;
  discrete?: boolean;
};
export type Session = {
  day: string;
  symbol: string | null;
  previous: string | null;
  pending: string | null;
  status: string;
  segments: [number, number][];
};
export type Timeline = {
  pins: Pins;
  features: Record<string, Feature>;
  sessions: Session[];
};
export type SessionWarmup = {
  available: number;
  required: number;
  history_from: string | null;
  earliest: string | null;
};
export type CalendarEvent = [number, string, string, string];
export type EventsResponse = {
  edition: string;
  events: CalendarEvent[];
  omitted: Record<string, number>;
};
export type Stretch = {
  day: string;
  symbol: string | null;
  start: number;
  end: number;
  start_utc: string;
  end_utc: string;
  length_seconds: number;
  explorer_url: string;
};
export type FindResponse = {
  product: string;
  condition: string;
  total_stretches: number;
  matched_seconds: number;
  defined_seconds: number;
  matched_dates: number;
  next: Stretch | null;
  prev: Stretch | null;
  stretches: Stretch[];
};
export type Polarity = "positive" | "negative" | "note";
export type Annotation = {
  id: string;
  created_at: string;
  product: string;
  tag: string;
  polarity: Polarity;
  note: string;
  start: number;
  end: number;
  at: number;
  at_utc: string;
  day: string;
  symbol: string | null;
  candle: string;
  step: number | null;
  columns: string[];
  where: string | null;
  pins: Pins;
  explorer_url: string;
};
export type InspectResponse = {
  meta: {
    product: string;
    start: number;
    end: number;
    start_utc: string;
    end_utc: string;
    explorer_url: string;
    inspect_command: string;
  };
  markdown: string;
};
export type ComparisonResponse = {
  tag: string;
  counts: { total: number; positive: number; negative: number; note: number };
  candidate_condition: string | null;
  markdown: string;
};

export function writeApi<T>(
  path: string,
  method: "POST" | "DELETE",
  body?: unknown,
): Promise<T> {
  return api<T>(path, {
    method,
    headers: {
      "X-Research-Client": "research-web",
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
    },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  });
}

export function parseUtcInput(raw: string): number | null {
  const text = raw.trim();
  if (!text) return null;
  if (/^-?\d+$/.test(text)) {
    const n = Number(text);
    return Number.isFinite(n) ? Math.trunc(n) : null;
  }
  let iso = text;
  if (iso.endsWith(" UTC")) iso = iso.slice(0, -4).trim() + "Z";
  if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(iso)) iso = iso.replace(" ", "T");
  if (/^\d{4}-\d{2}-\d{2}$/.test(iso)) iso += "T00:00:00Z";
  else if (!/[zZ]|[+-]\d{2}:?\d{2}$/.test(iso)) iso += "Z";
  const ms = Date.parse(iso);
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : null;
}

export function isDiscreteFeature(name: string, feature?: Feature): boolean {
  if (feature?.discrete !== undefined) return feature.discrete;
  if (feature?.unit === "flag") return true;
  return (
    /^(price_high_class|price_low_class|rsi_high_class|rsi_low_class|price_trend|rsi_trend|high_agreement|low_agreement|consolidating|opposing_breach|trend_invalidated|close_above_high|close_below_low|volume_confirmed_direction)_/.test(
      name,
    ) || name.endsWith(".approximate")
  );
}

export function warmupDetail(progress: SessionWarmup | undefined) {
  if (!progress) return "";
  const count = `${progress.available} of ${progress.required} prior sessions`;
  const earliest =
    progress.available < progress.required && progress.earliest
      ? ` · sufficient history possible ${progress.earliest} with continuous coverage`
      : "";
  return ` · ${count}${earliest}`;
}
export function useData<T>(url: string | null) {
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
export function useTimelineView(sessions: Session[]) {
  const [hash] = useState(() => new URLSearchParams(location.hash.slice(1)));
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
  return { axis, hash, initial };
}

export function sessionOpenView(axis: TradingAxis, session: Session): View {
  const [start, end] = session.segments[0];
  const u0 = axis.toU(start);
  return { u0, u1: Math.min(axis.total, u0 + Math.min(3600, end - start)) };
}

export function viewBounds(axis: TradingAxis, view: View) {
  return {
    start: Math.floor(axis.toT(view.u0)),
    end: Math.ceil(axis.toT(Math.max(view.u0, view.u1 - 1)) + 1),
  };
}

export function useLocation({
  product,
  start,
  end,
  selected,
  candle,
  step,
  pinned,
  where,
  pins,
}: {
  product: string;
  start: number;
  end: number;
  selected?: string[];
  candle?: string;
  step?: number;
  pinned?: number | null;
  where?: string;
  pins: Pins;
}) {
  const next = new URLSearchParams({
    p: product,
    a: String(start),
    b: String(end),
    pins: JSON.stringify(pins),
  });
  if (selected) next.set("c", selected.join(","));
  if (candle) next.set("candle", candle);
  if (step && step > 0) next.set("s", String(step));
  if (pinned !== undefined && pinned !== null) next.set("at", String(pinned));
  if (where) next.set("w", where);
  const hash = "#" + next;
  useEffect(() => {
    history.replaceState(null, "", hash);
  }, [hash]);
}
