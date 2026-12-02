import { useEffect, useRef, useState } from "react";

export type TimeWindow = { start: number; end: number };
export type SignalPoint = [
  time: number,
  value: number | null,
  trend: number | null,
  age?: number | null,
];
export type SignalPaneData = {
  kind: "price" | "rsi";
  frame: string;
  step: number;
  points: SignalPoint[];
  pivots: [
    confirmed: number,
    extreme: number,
    side: "high" | "low",
    level: number | null,
  ][];
};

const utc = (t: number) => new Date(t * 1000).toISOString().slice(11, 19);
const stamp = (t: number) =>
  new Date(t * 1000).toISOString().replace("T", " ").slice(0, 19);
const label = (n: number) => (Number.isInteger(n) ? String(n) : n.toFixed(2));
const W = 1000,
  H = 136,
  PAD = 13;

export function SignalPane({
  pane,
  range,
  cursor,
  setCursor,
  select,
  zoom,
  color,
}: {
  pane: SignalPaneData;
  range: TimeWindow;
  cursor: number | null;
  setCursor(t: number | null): void;
  select(range: TimeWindow): void;
  zoom(factor: number, anchor: number): void;
  color: string;
}) {
  const svg = useRef<SVGSVGElement>(null);
  const [origin, setOrigin] = useState<number | null>(null);
  const [activePivot, setActivePivot] = useState<
    SignalPaneData["pivots"][number] | null
  >(null);
  const crossesDate =
    Math.floor(range.start / 86400) !== Math.floor((range.end - 1) / 86400);
  function describePoint(point: SignalPoint) {
    const [time, value, trend, age] = point;
    const state =
      trend === null
        ? "trend unknown"
        : trend === 1
          ? "up"
          : trend === -1
            ? "down"
            : "mixed / flat";
    const parts = [
      crossesDate ? stamp(time) : utc(time),
      value === null ? "—" : label(value),
      state,
    ];
    if (age != null)
      parts.push(
        pane.kind === "rsi"
          ? "as of " + stamp(time - age)
          : age
            ? "carried " + age + "s"
            : "observed",
      );
    return parts.join(" · ");
  }
  const span = range.end - range.start;
  const x = (t: number) => ((t - range.start) / Math.max(1, span - 1)) * W;
  const timeAt = (clientX: number) => {
    const rect = svg.current!.getBoundingClientRect();
    const fraction = Math.max(
      0,
      Math.min(1, (clientX - rect.left) / rect.width),
    );
    return range.start + Math.round(fraction * (span - 1));
  };
  useEffect(() => {
    const node = svg.current!;
    const scroll = (e: WheelEvent) => {
      e.preventDefault();
      zoom(e.deltaY > 0 ? 1.6 : 1 / 1.6, timeAt(e.clientX));
    };
    node.addEventListener("wheel", scroll, { passive: false });
    return () => node.removeEventListener("wheel", scroll);
  });
  const values = pane.points.flatMap(([, v]) => (v === null ? [] : [v]));
  const levels = pane.pivots.flatMap((p) => (p[3] === null ? [] : [p[3]]));
  const domain = [...values, ...levels];
  const min = pane.kind === "rsi" || !domain.length ? 0 : Math.min(...domain);
  const max =
    pane.kind === "rsi" ? 100 : domain.length ? Math.max(...domain) : 1;
  const y = (v: number) =>
    max === min ? H / 2 : PAD + ((max - v) / (max - min)) * (H - PAD * 2);
  let line = "",
    up = "",
    down = "",
    dots = "";
  let previous: number | null = null;
  for (const [t, v, trend] of pane.points) {
    const px = x(t).toFixed(2);
    if (v !== null) {
      const py = y(v).toFixed(2);
      const connected = previous !== null && t - previous === pane.step;
      line += connected ? "H" + px + "V" + py : "M" + px + " " + py;
      if (!connected) dots += "M" + px + " " + py + "h0.1";
    }
    previous = v === null ? null : t;
    if (trend === 1) up += "M" + px + " 1v5";
    if (trend === -1) down += "M" + px + " " + (H - 1) + "v-5";
  }
  const point =
    cursor === null
      ? null
      : pane.points.find(([t]) => t <= cursor && cursor - t < pane.step);
  const title = pane.kind === "price" ? "Normalized price" : "RSI";
  const ticks = [max, (max + min) / 2, min];
  return (
    <section
      className="signal-pane"
      style={{ "--trace": color } as React.CSSProperties}
    >
      <div className="pane-title">
        <h2>
          <i />
          {title} <small>{pane.frame}</small>
        </h2>
        <span className="readout">
          {activePivot
            ? `${activePivot[2]} · extreme ${stamp(activePivot[1])} · confirmed ${stamp(activePivot[0])} UTC · level ${activePivot[3] == null ? "—" : label(activePivot[3])}`
            : point
              ? describePoint(point)
              : pane.kind === "price"
                ? "Ticks from first session close"
                : "Wilder RSI · 0–100"}
        </span>
      </div>
      <div className="plot-row">
        <div className="y-axis">
          {ticks.map((v, i) => (
            <span key={i}>{label(v)}</span>
          ))}
        </div>
        <div className="plot-area">
          <svg
            ref={svg}
            viewBox={`0 0 ${W} ${H}`}
            preserveAspectRatio="none"
            role="img"
            aria-label={`${title} ${pane.frame}, ${pane.points.length} decision times`}
            onPointerDown={(e) => {
              if (e.button !== 0) return;
              e.currentTarget.setPointerCapture(e.pointerId);
              setOrigin(timeAt(e.clientX));
            }}
            onPointerMove={(e) => setCursor(timeAt(e.clientX))}
            onPointerLeave={() => {
              if (origin === null) {
                setCursor(null);
                setActivePivot(null);
              }
            }}
            onPointerCancel={() => {
              setOrigin(null);
              setCursor(null);
            }}
            onPointerUp={(e) => {
              if (origin !== null) {
                const end = timeAt(e.clientX);
                if (Math.abs(end - origin) >= Math.max(2, span * 0.006))
                  select({
                    start: Math.min(end, origin),
                    end: Math.max(end, origin) + 1,
                  });
              }
              setOrigin(null);
            }}
          >
            {[0, 0.25, 0.5, 0.75, 1].map((q) => (
              <line
                key={q}
                x1={q * W}
                x2={q * W}
                y1={0}
                y2={H}
                stroke="#243640"
              />
            ))}
            {[PAD, H / 2, H - PAD].map((py) => (
              <line
                key={py}
                x1={0}
                x2={W}
                y1={py}
                y2={py}
                stroke="#283a43"
                strokeDasharray="3 5"
              />
            ))}
            <path
              d={line}
              fill="none"
              stroke={color}
              strokeWidth="1.4"
              vectorEffect="non-scaling-stroke"
            />
            <path
              d={dots}
              fill="none"
              stroke={color}
              strokeLinecap="round"
              strokeWidth="2"
            />
            <path d={up} stroke="#55d59a" />
            <path d={down} stroke="#ff807b" />
            {pane.pivots.map((p) => {
              if (p[3] === null) return null;
              const high = p[2] === "high";
              return (
                <path
                  key={p[0] + p[2]}
                  transform={`translate(${x(p[0])} ${y(p[3])})`}
                  d={high ? "M0 0l-4 -6h8z" : "M0 0l-4 6h8z"}
                  fill={high ? "#ffab88" : "#7adcc5"}
                  onPointerEnter={() => setActivePivot(p)}
                  onPointerLeave={() => setActivePivot(null)}
                >
                  <title>{`Pivot ${p[2]} · level ${label(p[3])} · extreme ${stamp(p[1])} · confirmed ${stamp(p[0])} UTC`}</title>
                </path>
              );
            })}
            {cursor !== null && (
              <line
                x1={x(cursor)}
                x2={x(cursor)}
                y1={0}
                y2={H}
                stroke="#adc2c5"
                pointerEvents="none"
              />
            )}
            {origin !== null && cursor !== null && (
              <rect
                x={Math.min(x(origin), x(cursor))}
                width={Math.abs(x(origin) - x(cursor))}
                height={H}
                fill="#78dacf"
                opacity=".18"
                pointerEvents="none"
              />
            )}
          </svg>
          {!values.length && (
            <span className="no-values">
              {pane.points.length
                ? "No ready values in this interval"
                : "No completed rows in this interval"}
            </span>
          )}
        </div>
      </div>
      <div className="x-axis">
        {[0, 0.25, 0.5, 0.75, 1].map((q) => {
          const tick = range.start + Math.round((span - 1) * q);
          return (
            <span key={q}>
              {crossesDate ? stamp(tick).slice(5, 16) : utc(tick)}
            </span>
          );
        })}
      </div>
    </section>
  );
}
