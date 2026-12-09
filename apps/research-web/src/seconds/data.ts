import { useEffect, useMemo, useState } from "react";
import { TradingAxis, type View } from "@lib/research-charts";
import { api } from "@/api";

export type Pins = Record<string, string>;
type Feature = { description: string; readiness: string; unit: string };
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
  pins,
}: {
  product: string;
  start: number;
  end: number;
  selected?: string[];
  candle?: string;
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
  const hash = "#" + next;
  useEffect(() => {
    history.replaceState(null, "", hash);
  }, [hash]);
}
