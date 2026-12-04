import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
} from "react";
import { TradingAxis } from "./axis";
import { TimeChartEngine, type EngineOptions } from "./engine";
import type { Content, View } from "./types";

export type TimeChartHandle = {
  getView(): View;
  setView(view: View, animate?: boolean): void;
  plotWidth(): number;
};

export type TimeChartProps = EngineOptions & {
  axis: TradingAxis;
  content: Content;
  weights?: Record<string, number>;
  className?: string;
  /** Names the chart for assistive technology. The values are read from the overlays. */
  label?: string;
};

/** Fills its container. The parent positions it; overlays sit on top as siblings. */
export const TimeChart = forwardRef<TimeChartHandle, TimeChartProps>(
  function TimeChart(
    { axis, content, weights, className, label, ...options },
    ref,
  ) {
    const root = useRef<HTMLDivElement>(null);
    const engine = useRef<TimeChartEngine | null>(null);
    const latest = useRef(options);
    latest.current = options;

    useLayoutEffect(() => {
      // Callbacks read the latest props, so the engine is built once.
      const chart = new TimeChartEngine(root.current!, {
        theme: latest.current.theme,
        minSpan: latest.current.minSpan,
        formatTime: (t, kind) => latest.current.formatTime(t, kind),
        onView: (view, settled) => latest.current.onView?.(view, settled),
        onNavigate: () => latest.current.onNavigate?.(),
        onCursor: (cursor) => latest.current.onCursor?.(cursor),
        onClick: (cursor) => latest.current.onClick?.(cursor),
        onDoubleClick: (cursor) => latest.current.onDoubleClick?.(cursor),
        onWeights: (changed) => latest.current.onWeights?.(changed),
      });
      engine.current = chart;
      return () => {
        chart.destroy();
        engine.current = null;
      };
    }, []);

    useLayoutEffect(() => engine.current?.setAxis(axis), [axis]);
    useLayoutEffect(() => engine.current?.setContent(content), [content]);
    useLayoutEffect(() => {
      if (weights) engine.current?.setWeights(weights);
    }, [weights]);
    // A new formatter (for example another time zone) changes every label.
    const format = options.formatTime;
    useEffect(() => engine.current?.redraw(), [format]);

    useImperativeHandle(
      ref,
      () => ({
        getView: () => engine.current?.getView() ?? { u0: 0, u1: 1 },
        setView: (view, animate) => engine.current?.setView(view, animate),
        plotWidth: () => engine.current?.plotWidth() ?? 1,
      }),
      [],
    );

    return (
      <div
        ref={root}
        role="img"
        aria-label={label}
        className={className}
        style={{ position: "absolute", inset: 0, overflow: "hidden" }}
      />
    );
  },
);
