import { TradingAxis } from "./axis";
import type {
  Band,
  Content,
  Cursor,
  Hit,
  Layer,
  Marker,
  Pane,
  Series,
  Theme,
  View,
  VLine,
} from "./types";

export const AXIS_WIDTH = 64;
export const TIME_HEIGHT = 24;
const MIN_PANE = 34;
const HIT = 7;

export const DARK: Theme = {
  surface: "#10161b",
  grid: "#1d262d",
  border: "#2b3740",
  text: "#dfe7ea",
  muted: "#93a1aa",
  crosshair: "#7d8d97",
  font: '11px "IBM Plex Mono", ui-monospace, Menlo, monospace',
};

export type EngineOptions = {
  theme?: Theme;
  minSpan?: number;
  formatTime(t: number, kind: "time" | "seconds" | "date" | "full"): string;
  onView?(view: View, settled: boolean): void;
  /** A user gesture committed an animated move of the view. Called before the animation,
   * which reports `onView` only when it ends, so a caller can drop work that would move
   * the view in the meantime. */
  onNavigate?(): void;
  onCursor?(cursor: Cursor | null): void;
  onClick?(cursor: Cursor): void;
  onDoubleClick?(cursor: Cursor): void;
  onWeights?(weights: Record<string, number>): void;
};

type Rect = { left: number; top: number; width: number; height: number };
type Laid = { pane: Pane; rect: Rect; min: number; max: number; inset: number };

function lower(values: ArrayLike<number>, target: number) {
  let lo = 0;
  let hi = values.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (values[mid] < target) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function niceStep(span: number, count: number) {
  const raw = span / Math.max(1, count);
  const power = 10 ** Math.floor(Math.log10(raw));
  const unit = raw / power;
  return (unit <= 1 ? 1 : unit <= 2 ? 2 : unit <= 5 ? 5 : 10) * power;
}

function decimals(step: number) {
  return Math.max(0, Math.min(6, -Math.floor(Math.log10(step) + 1e-9)));
}

/**
 * A multi-pane canvas chart on a trading-time axis. It owns the viewport while the pointer
 * moves and reports each change, so panning never waits on the application.
 */
type PlannedVLine = {
  line: VLine;
  x: number;
  order: number;
  priority: number;
};

type PlacedVLineLabel = PlannedVLine & { width: number };

function planVlines(
  items: VLine[],
  toX: (t: number) => number,
  rectWidth: number,
  measureLabel: (label: string) => number,
  labels: boolean,
): { paint: PlannedVLine[]; labels: PlacedVLineLabel[] } {
  const visible: PlannedVLine[] = [];
  for (let i = 0; i < items.length; i++) {
    const line = items[i];
    const x = Math.round(toX(line.t)) + 0.5;
    if (x < -1 || x > rectWidth + 1) continue;
    visible.push({ line, x, order: i, priority: line.priority ?? 0 });
  }
  if (!visible.length) return { paint: [], labels: [] };

  // Use one precedence order (highest priority first, earlier input order wins ties) for both
  // label reservation and stroke painting (reversed so the winner paints last / on top).
  const byPrecedence = [...visible].sort(
    (a, b) => b.priority - a.priority || a.order - b.order,
  );
  const paint = [...byPrecedence].reverse();
  if (!labels) return { paint, labels: [] };

  const placed: PlacedVLineLabel[] = [];
  const intervals: [number, number][] = [];
  for (const item of byPrecedence) {
    if (!item.line.label) continue;
    const width = measureLabel(item.line.label) + 8;
    const right = item.x + width + 4;
    if (intervals.some(([a, b]) => item.x < b && right > a)) continue;
    intervals.push([item.x, right]);
    placed.push({ ...item, width });
  }
  return { paint, labels: placed };
}

export class TimeChartEngine {
  private base = document.createElement("canvas");
  private top = document.createElement("canvas");
  private axis = new TradingAxis([]);
  private content: Content = { panes: [] };
  private view: View = { u0: 0, u1: 1 };
  private weights: Record<string, number> = {};
  private width = 0;
  private height = 0;
  private laid: Laid[] = [];
  private us = new WeakMap<object, Float64Array>();
  private frame = 0;
  private dirty = { base: false, top: false };
  private pointer: { x: number; y: number } | null = null;
  private cursor: Cursor | null = null;
  private drag:
    | { kind: "pan"; x: number; y: number; view: View; moved: boolean }
    | { kind: "select"; x: number; moved: boolean }
    | { kind: "resize"; index: number; y: number; heights: number[] }
    | null = null;
  private touches = new Map<number, { x: number; y: number }>();
  private pinch: { distance: number; view: View; center: number } | null = null;
  private animation = 0;
  private settle = 0;
  private observer: ResizeObserver;
  private theme: Theme;

  constructor(
    private root: HTMLElement,
    private options: EngineOptions,
  ) {
    this.theme = options.theme ?? DARK;
    for (const canvas of [this.base, this.top]) {
      canvas.style.cssText =
        "position:absolute;inset:0;width:100%;height:100%;display:block";
      root.appendChild(canvas);
    }
    this.top.style.touchAction = "none";
    this.top.style.cursor = "crosshair";
    this.top.addEventListener("pointerdown", this.onDown);
    this.top.addEventListener("pointermove", this.onMove);
    this.top.addEventListener("pointerup", this.onUp);
    this.top.addEventListener("pointercancel", this.onUp);
    this.top.addEventListener("pointerleave", this.onLeave);
    this.top.addEventListener("wheel", this.onWheel, { passive: false });
    this.top.addEventListener("dblclick", this.onDouble);
    this.observer = new ResizeObserver(() => this.resize());
    this.observer.observe(root);
    this.resize();
  }

  destroy() {
    cancelAnimationFrame(this.frame);
    cancelAnimationFrame(this.animation);
    clearTimeout(this.settle);
    this.observer.disconnect();
    this.base.remove();
    this.top.remove();
  }

  /** Draw again after something the callbacks return has changed. */
  redraw() {
    this.invalidate(true);
  }

  setAxis(axis: TradingAxis) {
    this.axis = axis;
    this.us = new WeakMap();
    this.invalidate(true);
  }

  setContent(content: Content) {
    this.content = content;
    this.invalidate(true);
  }

  setWeights(weights: Record<string, number>) {
    this.weights = { ...weights };
    this.invalidate(true);
  }

  getView(): View {
    return { ...this.view };
  }

  /** Width of the plot in CSS pixels, without the value axis. */
  plotWidth() {
    return Math.max(1, this.width - AXIS_WIDTH);
  }

  setView(view: View, animate = false) {
    cancelAnimationFrame(this.animation);
    this.animation = 0;
    clearTimeout(this.settle);
    this.settle = 0;
    const target = this.clamp(view, true);
    if (!animate) {
      this.view = target;
      this.invalidate(true);
      return;
    }
    const from = this.view;
    const started = performance.now();
    const tick = (now: number) => {
      const k = Math.min(1, (now - started) / 220);
      const e = 1 - (1 - k) ** 3;
      this.view = {
        u0: from.u0 + (target.u0 - from.u0) * e,
        u1: from.u1 + (target.u1 - from.u1) * e,
      };
      this.invalidate(true);
      if (k < 1) this.animation = requestAnimationFrame(tick);
      else {
        this.animation = 0;
        this.options.onView?.(this.getView(), true);
      }
    };
    this.animation = requestAnimationFrame(tick);
  }

  private rightEdgeT(): number {
    return this.axis.causalEnd(this.view.u1);
  }

  private clamp(view: View, preserveRight = false): View {
    const total = Math.max(1, this.axis.total);
    const least = Math.min(total, this.options.minSpan ?? 30);
    const rawSpan = view.u1 - view.u0;
    let span = Math.max(least, Math.min(rawSpan, total * 1.2));
    if (!Number.isFinite(span)) span = total;
    const slack = span * 0.5;
    const minRight = Math.min(1, total);
    const targetRight = preserveRight ? Math.max(minRight, view.u1) : view.u1;
    const desiredU0 =
      preserveRight &&
      Number.isFinite(rawSpan) &&
      (rawSpan < span || view.u1 < minRight)
        ? targetRight - span
        : view.u0;
    const existingLeft =
      this.drag?.kind === "pan" ? this.drag.view.u0 : this.view.u0;
    let minU0 = preserveRight ? -slack : Math.min(-slack, existingLeft);
    if (preserveRight && targetRight < slack) {
      minU0 = Math.min(minU0, targetRight - span);
    }
    const u0 = Math.max(minU0, Math.min(desiredU0, total + slack - span));
    return { u0, u1: u0 + span };
  }

  private userView(view: View, preserveRight = false) {
    cancelAnimationFrame(this.animation);
    this.animation = 0;
    this.view = this.clamp(view, preserveRight);
    this.invalidate(true);
    this.options.onView?.(this.getView(), false);
    clearTimeout(this.settle);
    this.settle = window.setTimeout(() => {
      this.settle = 0;
      this.options.onView?.(this.getView(), true);
    }, 140);
  }

  resize() {
    const rect = this.root.getBoundingClientRect();
    const ratio = window.devicePixelRatio || 1;
    this.width = Math.max(1, Math.round(rect.width));
    this.height = Math.max(1, Math.round(rect.height));
    for (const canvas of [this.base, this.top]) {
      canvas.width = Math.round(this.width * ratio);
      canvas.height = Math.round(this.height * ratio);
    }
    this.invalidate(true);
    if (this.axis.spans.length && !this.animation && !this.settle)
      this.options.onView?.(this.getView(), true);
  }

  private invalidate(base: boolean) {
    this.dirty.base ||= base;
    this.dirty.top = true;
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = 0;
      // Clear first: a callback fired while drawing may invalidate again for the next frame.
      const { base } = this.dirty;
      this.dirty = { base: false, top: false };
      if (base) this.drawBase();
      this.drawTop();
    });
  }

  // Geometry

  private x(u: number) {
    return (
      ((u - this.view.u0) / (this.view.u1 - this.view.u0)) * this.plotWidth()
    );
  }

  private uAt(x: number) {
    return (
      this.view.u0 + (x / this.plotWidth()) * (this.view.u1 - this.view.u0)
    );
  }

  private xt(t: number) {
    return this.x(this.axis.toU(t));
  }

  private positions(t: number[]) {
    let found = this.us.get(t);
    if (!found) {
      found = new Float64Array(t.length);
      for (let i = 0; i < t.length; i++) found[i] = this.axis.toU(t[i]);
      this.us.set(t, found);
    }
    return found;
  }

  private visible(us: Float64Array): [number, number] {
    return [
      Math.max(0, lower(us, this.view.u0) - 1),
      Math.min(us.length, lower(us, this.view.u1) + 2),
    ];
  }

  private layout() {
    const panes = this.content.panes;
    const available = this.height - TIME_HEIGHT;
    const fixed = panes.reduce((sum, p) => sum + (p.height ?? 0), 0);
    const flexible = panes.filter((p) => p.height === undefined);
    const weight = (p: Pane) => this.weights[p.id] ?? p.weight ?? 1;
    const total = flexible.reduce((sum, p) => sum + weight(p), 0) || 1;
    const free = Math.max(flexible.length * MIN_PANE, available - fixed);
    let top = 0;
    this.laid = panes.map((pane) => {
      const height = pane.height ?? (free * weight(pane)) / total;
      const rect = { left: 0, top, width: this.plotWidth(), height };
      top += height;
      const [min, max] = this.range(pane);
      return {
        pane,
        rect,
        min,
        max,
        inset: Math.min(pane.inset ?? 0, height / 2),
      };
    });
  }

  private range(pane: Pane): [number, number] {
    if (pane.range) return pane.range;
    let min = Infinity;
    let max = -Infinity;
    let floor = false;
    const add = (v: number | null | undefined) => {
      if (v == null || !Number.isFinite(v)) return;
      if (v < min) min = v;
      if (v > max) max = v;
    };
    for (const layer of pane.layers) {
      if (layer.type === "candles") {
        const [lo, hi] = this.visible(this.positions(layer.t));
        for (let i = lo; i < hi; i++) {
          add(layer.l[i]);
          add(layer.h[i]);
        }
      } else if (layer.type === "line" && !layer.free) {
        const [lo, hi] = this.visible(this.positions(layer.t));
        for (let i = lo; i < hi; i++) add(layer.y[i]);
      } else if (layer.type === "bars") {
        const [lo, hi] = this.visible(this.positions(layer.t));
        for (let i = lo; i < hi; i++) add(layer.y[i]);
        if (min >= 0) floor = true;
      } else if (layer.type === "markers" && layer.scale) {
        const t0 = this.axis.toT(this.view.u0);
        const t1 = this.axis.toT(this.view.u1);
        const edgeT = this.rightEdgeT();
        for (const m of layer.items)
          if (
            m.t >= t0 &&
            m.t <= t1 &&
            (m.knownAt === undefined || m.knownAt <= edgeT)
          )
            add(m.y);
      }
    }
    if (min > max) return [0, 1];
    if (min === max) {
      const pad = Math.abs(min) * 0.001 || 1;
      return [min - pad, max + pad];
    }
    const pad = (max - min) * 0.08;
    let lo = floor ? 0 : min - pad;
    let hi = max + pad;
    if (pane.minSpan && hi - lo < pane.minSpan) {
      const mid = (lo + hi) / 2;
      lo = mid - pane.minSpan / 2;
      hi = mid + pane.minSpan / 2;
    }
    if (pane.bounds) {
      const [least, most] = pane.bounds;
      if (lo < least) [lo, hi] = [least, Math.min(most, hi + least - lo)];
      if (hi > most) [lo, hi] = [Math.max(least, lo - (hi - most)), most];
    }
    return [lo, hi];
  }

  private y(laid: Laid, value: number) {
    const { rect, min, max, inset } = laid;
    return (
      rect.top + inset + ((max - value) / (max - min)) * (rect.height - inset)
    );
  }

  // Drawing

  private context(canvas: HTMLCanvasElement) {
    const ctx = canvas.getContext("2d")!;
    const ratio = canvas.width / this.width;
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.font = this.theme.font;
    ctx.textBaseline = "middle";
    return ctx;
  }

  private drawBase() {
    const ctx = this.context(this.base);
    const theme = this.theme;
    ctx.fillStyle = theme.surface;
    ctx.fillRect(0, 0, this.width, this.height);
    if (!this.axis.spans.length) return;
    this.layout();
    const plot = this.plotWidth();
    const bottom = this.height - TIME_HEIGHT;
    const ticks = this.axis.ticks(
      this.view.u0,
      this.view.u1,
      plot,
      this.options.formatTime,
    );

    for (const laid of this.laid) {
      const { pane, rect } = laid;
      ctx.save();
      ctx.beginPath();
      ctx.rect(rect.left, rect.top, rect.width, rect.height);
      ctx.clip();
      this.bands(ctx, this.content.bands ?? [], rect);
      const strips = pane.layers.some((l) => l.type === "strips");
      const values = strips ? [] : this.valueTicks(laid);
      ctx.fillStyle = theme.grid;
      for (const tick of ticks)
        ctx.fillRect(Math.round(this.x(tick.u)), rect.top, 1, rect.height);
      for (const v of values)
        ctx.fillRect(0, Math.round(this.y(laid, v)), plot, 1);
      for (const layer of pane.layers) this.layer(ctx, laid, layer);
      this.lines(ctx, this.verticalLines(pane), rect, laid === this.laid[0]);
      ctx.restore();
      ctx.fillStyle = theme.muted;
      ctx.textAlign = "left";
      const format = pane.format ?? this.formatter(laid);
      for (const v of values) {
        const y = this.y(laid, v);
        if (y > rect.top + 7 && y < rect.top + rect.height - 7)
          ctx.fillText(format(v), plot + 7, y);
      }
      ctx.fillStyle = theme.border;
      ctx.fillRect(0, Math.round(rect.top + rect.height) - 1, this.width, 1);
    }
    ctx.fillStyle = theme.border;
    ctx.fillRect(plot, 0, 1, bottom);
    ctx.textAlign = "center";
    for (const tick of ticks) {
      const x = this.x(tick.u);
      if (x < 24 || x > plot - 24) continue;
      ctx.fillStyle = tick.major ? theme.text : theme.muted;
      ctx.fillText(tick.label, x, bottom + TIME_HEIGHT / 2);
    }
  }

  private valueTicks(laid: Laid) {
    if (laid.pane.ticks && laid.pane.range) return laid.pane.ticks;
    const { min, max, rect } = laid;
    const step = niceStep(max - min, (rect.height - laid.inset) / 46);
    const ticks = [];
    for (let v = Math.ceil(min / step) * step; v <= max; v += step)
      ticks.push(v);
    return ticks;
  }

  private formatter(laid: Laid) {
    const places = decimals(
      niceStep(laid.max - laid.min, laid.rect.height / 46),
    );
    return (v: number) => v.toFixed(places);
  }

  private bands(ctx: CanvasRenderingContext2D, items: Band[], rect: Rect) {
    for (const band of items) {
      const x0 = this.xt(band.t0);
      const x1 = this.xt(band.t1);
      if (x1 < 0 || x0 > rect.width) continue;
      ctx.fillStyle = band.color;
      ctx.fillRect(x0, rect.top, Math.max(1, x1 - x0), rect.height);
    }
  }

  private verticalLines(pane?: Pane) {
    const lines = this.content.vlines ?? [];
    return pane?.vlines?.length ? [...lines, ...pane.vlines] : lines;
  }

  private lines(
    ctx: CanvasRenderingContext2D,
    items: VLine[],
    rect: Rect,
    labels: boolean,
  ) {
    const { paint, labels: placed } = planVlines(
      items,
      (t) => this.xt(t),
      rect.width,
      (text) => ctx.measureText(text).width,
      labels,
    );
    if (!paint.length) return;

    for (const { line, x } of paint) {
      ctx.strokeStyle = line.color;
      ctx.lineWidth = 1;
      ctx.setLineDash(line.dash ?? []);
      ctx.beginPath();
      ctx.moveTo(x, rect.top);
      ctx.lineTo(x, rect.top + rect.height);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    if (!placed.length) return;
    const y = rect.top + rect.height - 10;
    for (const { line, x, width } of placed) {
      ctx.fillStyle = this.theme.surface;
      ctx.globalAlpha = 0.86;
      ctx.fillRect(x + 1, y - 7, width, 14);
      ctx.globalAlpha = 1;
      ctx.fillStyle = line.color;
      ctx.fillRect(x + 1, y - 7, 2, 14);
      ctx.fillStyle = this.theme.muted;
      ctx.textAlign = "left";
      ctx.fillText(line.label!, x + 6, y);
    }
  }

  private left(us: Float64Array, i: number, step: number) {
    return Math.max(us[i] - step, i > 0 ? us[i - 1] : -Infinity);
  }

  private layer(ctx: CanvasRenderingContext2D, laid: Laid, layer: Layer) {
    const { rect } = laid;
    switch (layer.type) {
      case "candles": {
        const us = this.positions(layer.t);
        const [lo, hi] = this.visible(us);
        const paths = [new Path2D(), new Path2D()];
        for (let i = lo; i < hi; i++) {
          const o = layer.o[i];
          const c = layer.c[i];
          const h = layer.h[i];
          const l = layer.l[i];
          if (o == null || c == null || h == null || l == null) continue;
          const x0 = this.x(this.left(us, i, layer.step));
          const x1 = this.x(us[i]);
          const body = Math.min(15, (x1 - x0) * 0.72);
          const center = (x0 + x1) / 2;
          const path = paths[c >= o ? 0 : 1];
          const top = this.y(laid, h);
          const low = this.y(laid, l);
          if (body < 2.5) {
            path.rect(center - 0.5, top, 1, Math.max(1, low - top));
            continue;
          }
          const a = this.y(laid, Math.max(o, c));
          const b = this.y(laid, Math.min(o, c));
          path.rect(Math.round(center) - 0.5, top, 1, Math.max(1, low - top));
          path.rect(center - body / 2, a, body, Math.max(1, b - a));
        }
        ctx.fillStyle = layer.up;
        ctx.fill(paths[0]);
        ctx.fillStyle = layer.down;
        ctx.fill(paths[1]);
        break;
      }
      case "line": {
        const us = this.positions(layer.t);
        const [lo, hi] = this.visible(us);
        ctx.strokeStyle = ctx.fillStyle = layer.color;
        ctx.lineWidth = layer.width ?? 1.5;
        ctx.lineJoin = "round";
        ctx.setLineDash(layer.dash ?? []);
        ctx.beginPath();
        if (layer.stepped) {
          let held: number | null = null;
          for (let i = lo; i < hi; i++) {
            const v = layer.y[i];
            if (v == null) {
              held = null;
              continue;
            }
            const y = Math.round(this.y(laid, v)) + 0.5;
            const from = this.left(us, i, layer.step ?? 0);
            if (held !== v || (i > 0 && from > us[i - 1]))
              ctx.moveTo(this.x(from), y);
            ctx.lineTo(this.x(us[i]), y);
            held = v;
          }
          ctx.stroke();
        } else {
          const gap = layer.gap ?? Infinity;
          let open = false;
          const dots = new Path2D();
          for (let i = lo; i < hi; i++) {
            const v = layer.y[i];
            if (v == null) {
              open = false;
              continue;
            }
            const x = this.x(us[i]);
            const y = this.y(laid, v);
            const joined = open && layer.t[i] - layer.t[i - 1] <= gap;
            if (joined) ctx.lineTo(x, y);
            else {
              ctx.moveTo(x, y);
              const next = layer.y[i + 1];
              if (next == null || layer.t[i + 1] - layer.t[i] > gap)
                dots.rect(x - 1, y - 1, 2, 2);
            }
            open = true;
          }
          ctx.stroke();
          ctx.fill(dots);
        }
        ctx.setLineDash([]);
        break;
      }
      case "bars": {
        const us = this.positions(layer.t);
        const [lo, hi] = this.visible(us);
        const zero = this.y(laid, Math.max(laid.min, 0));
        const fixed = typeof layer.color === "string" ? layer.color : null;
        if (fixed) ctx.fillStyle = fixed;
        for (let i = lo; i < hi; i++) {
          const v = layer.y[i];
          if (v == null) continue;
          const x0 = this.x(this.left(us, i, layer.step));
          const x1 = this.x(us[i]);
          const inset = x1 - x0 > 4 ? 1 : 0;
          const y = this.y(laid, v);
          if (!fixed) ctx.fillStyle = (layer.color as (i: number) => string)(i);
          ctx.fillRect(
            x0 + inset,
            Math.min(y, zero),
            Math.max(1, x1 - x0 - inset * 2),
            Math.max(1, Math.abs(zero - y)),
          );
        }
        break;
      }
      case "strips": {
        const edgeT = this.rightEdgeT();
        const us = this.positions(layer.t);
        const lefts = layer.starts ? this.positions(layer.starts) : null;
        const [lo, hi] = this.visible(us);
        const rowHeight = rect.height / layer.rows.length;
        layer.rows.forEach((row, r) => {
          const top = rect.top + r * rowHeight;
          let color: string | null = null;
          let start = 0;
          let end = 0;
          const flush = () => {
            if (!color) return;
            ctx.fillStyle = color;
            ctx.fillRect(
              start,
              top + 1,
              Math.max(1, end - start),
              Math.max(1, rowHeight - 2),
            );
          };
          for (let i = lo; i < hi; i++) {
            const next = row.color(i, edgeT);
            const from = this.x(
              lefts ? lefts[i] : this.left(us, i, layer.step),
            );
            if (next !== color || from > end + 0.5) {
              flush();
              color = next;
              start = from;
            }
            end = this.x(us[i]);
          }
          flush();
        });
        ctx.textAlign = "left";
        layer.rows.forEach((row, r) => {
          const y = rect.top + (r + 0.5) * rowHeight;
          const width = ctx.measureText(row.label).width + 10;
          ctx.fillStyle = this.theme.surface;
          ctx.globalAlpha = 0.8;
          ctx.fillRect(0, y - rowHeight / 2 + 1, width, rowHeight - 2);
          ctx.globalAlpha = 1;
          ctx.fillStyle = this.theme.muted;
          ctx.fillText(row.label, 5, y + 0.5);
        });
        break;
      }
      case "bands":
        this.bands(ctx, layer.items, rect);
        break;
      case "boxes":
        for (const box of layer.items) {
          const x0 = this.xt(box.t0);
          const x1 = this.xt(box.t1);
          if (x1 < 0 || x0 > rect.width) continue;
          const y0 = this.y(laid, box.y0);
          const y1 = this.y(laid, box.y1);
          const width = Math.max(1, x1 - x0);
          ctx.fillStyle = box.color;
          ctx.fillRect(x0, Math.min(y0, y1), width, Math.abs(y1 - y0));
          if (box.stroke) {
            ctx.strokeStyle = box.stroke;
            ctx.lineWidth = 1;
            ctx.setLineDash(box.dash ?? []);
            ctx.strokeRect(
              x0 + 0.5,
              Math.min(y0, y1) + 0.5,
              width,
              Math.abs(y1 - y0),
            );
            ctx.setLineDash([]);
          }
        }
        break;
      case "segments": {
        const edgeT = this.rightEdgeT();
        for (const s of layer.items) {
          if (s.knownAt !== undefined && s.knownAt > edgeT) continue;
          const x0 = this.xt(s.t0);
          const x1 = this.xt(s.t1);
          if (Math.max(x0, x1) < 0 || Math.min(x0, x1) > rect.width) continue;
          ctx.strokeStyle = s.color;
          ctx.lineWidth = s.width ?? 1;
          ctx.setLineDash(s.dash ?? []);
          ctx.beginPath();
          ctx.moveTo(x0, this.y(laid, s.y0));
          ctx.lineTo(x1, this.y(laid, s.y1));
          ctx.stroke();
          ctx.setLineDash([]);
        }
        break;
      }
      case "markers": {
        const edgeT = this.rightEdgeT();
        for (const m of layer.items) {
          if (m.knownAt !== undefined && m.knownAt > edgeT) continue;
          const x = this.xt(m.t);
          if (x < -12 || x > rect.width + 12) continue;
          this.marker(ctx, m, x, this.y(laid, m.y));
        }
        break;
      }
      case "hlines":
        for (const line of layer.items) {
          const y = Math.round(this.y(laid, line.y)) + 0.5;
          ctx.strokeStyle = line.color;
          ctx.lineWidth = 1;
          ctx.setLineDash(line.dash ?? []);
          ctx.beginPath();
          ctx.moveTo(0, y);
          ctx.lineTo(rect.width, y);
          ctx.stroke();
          ctx.setLineDash([]);
          if (line.label) {
            ctx.fillStyle = this.theme.muted;
            ctx.textAlign = "right";
            ctx.fillText(line.label, rect.width - 6, y - 7);
          }
        }
        break;
    }
  }

  private marker(
    ctx: CanvasRenderingContext2D,
    m: Marker,
    x: number,
    y: number,
    ring = false,
  ) {
    const s = m.size ?? 5;
    ctx.beginPath();
    switch (m.shape) {
      case "up":
        ctx.moveTo(x, y - s);
        ctx.lineTo(x + s, y + s * 0.8);
        ctx.lineTo(x - s, y + s * 0.8);
        ctx.closePath();
        break;
      case "down":
        ctx.moveTo(x, y + s);
        ctx.lineTo(x + s, y - s * 0.8);
        ctx.lineTo(x - s, y - s * 0.8);
        ctx.closePath();
        break;
      case "diamond":
        ctx.moveTo(x, y - s);
        ctx.lineTo(x + s, y);
        ctx.lineTo(x, y + s);
        ctx.lineTo(x - s, y);
        ctx.closePath();
        break;
      case "square":
        ctx.rect(x - s * 0.8, y - s * 0.8, s * 1.6, s * 1.6);
        break;
      case "cross":
        ctx.moveTo(x - s, y - s);
        ctx.lineTo(x + s, y + s);
        ctx.moveTo(x + s, y - s);
        ctx.lineTo(x - s, y + s);
        break;
      default:
        ctx.arc(x, y, s, 0, Math.PI * 2);
    }
    ctx.lineWidth = ring ? 2 : 1.5;
    if (ring) {
      ctx.strokeStyle = this.theme.text;
      ctx.stroke();
      return;
    }
    if (m.shape === "cross" || m.hollow) {
      ctx.strokeStyle = m.color;
      ctx.lineWidth = m.shape === "cross" ? 2 : 1.5;
      ctx.stroke();
    } else {
      ctx.fillStyle = m.color;
      ctx.fill();
      ctx.strokeStyle = this.theme.surface;
      ctx.lineWidth = 1;
      ctx.stroke();
    }
    if (m.text) {
      ctx.fillStyle = this.theme.muted;
      ctx.textAlign = "center";
      ctx.fillText(m.text, x, m.shape === "up" ? y + s + 8 : y - s - 7);
    }
  }

  private drawTop() {
    const ctx = this.context(this.top);
    const theme = this.theme;
    ctx.clearRect(0, 0, this.width, this.height);
    if (!this.laid.length) return;
    const plot = this.plotWidth();
    const bottom = this.height - TIME_HEIGHT;
    const cursor = this.locate();
    if (cursor !== this.cursor) {
      this.cursor = cursor;
      this.options.onCursor?.(cursor);
    }
    const snap = this.content.snap;
    if (cursor && cursor.index !== null && snap) {
      const us = this.positions(snap);
      const starts = this.content.snapStarts
        ? this.positions(this.content.snapStarts)
        : null;
      const x0 = this.x(
        starts
          ? starts[cursor.index]
          : this.left(us, cursor.index, this.content.snapStep ?? 0),
      );
      const x1 = this.x(us[cursor.index]);
      ctx.fillStyle = "rgba(190, 210, 220, 0.07)";
      ctx.fillRect(x0, 0, Math.max(1, x1 - x0), bottom);
    }
    for (const laid of this.laid) {
      const items =
        laid.pane.legend?.(cursor?.index ?? null, cursor?.t ?? null) ?? [];
      const { rect } = laid;
      ctx.save();
      ctx.beginPath();
      ctx.rect(rect.left, rect.top, rect.width, rect.height);
      ctx.clip();
      const strips = laid.pane.layers.some((l) => l.type === "strips");
      let x = 10;
      const y = rect.top + laid.inset + 11;
      ctx.textAlign = "left";
      if (!strips) {
        const width =
          ctx.measureText(laid.pane.title).width +
          items.reduce(
            (sum, item) =>
              sum +
              ctx.measureText(item.label + " " + (item.value ?? "")).width +
              22,
            12,
          );
        ctx.fillStyle = theme.surface;
        ctx.globalAlpha = 0.78;
        ctx.fillRect(4, y - 9, Math.min(width + 8, rect.width - 8), 18);
        ctx.globalAlpha = 1;
        ctx.fillStyle = theme.text;
        ctx.fillText(laid.pane.title, x, y);
        x += ctx.measureText(laid.pane.title).width + 12;
        for (const item of items) {
          if (item.color) {
            ctx.fillStyle = item.color;
            ctx.fillRect(x, y - 4, 8, 8);
            x += 12;
          }
          ctx.fillStyle = theme.muted;
          ctx.fillText(item.label, x, y);
          x += ctx.measureText(item.label).width + 5;
          if (item.value !== undefined) {
            ctx.fillStyle = theme.text;
            ctx.fillText(item.value, x, y);
            x += ctx.measureText(item.value).width;
          }
          x += 10;
        }
      }
      ctx.restore();
    }
    if (this.drag?.kind === "select" && this.pointer) {
      const a = Math.min(this.drag.x, this.pointer.x);
      ctx.fillStyle = "rgba(51, 140, 237, 0.18)";
      ctx.fillRect(a, 0, Math.abs(this.pointer.x - this.drag.x), bottom);
    }
    if (!cursor || !this.pointer) return;
    const x = Math.round(this.pointer.x) + 0.5;
    ctx.strokeStyle = theme.crosshair;
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(x, 0);
    ctx.lineTo(x, bottom);
    const laid = this.laid.find((l) => l.pane.id === cursor.pane);
    if (laid && cursor.value !== null) {
      const y = Math.round(this.pointer.y) + 0.5;
      ctx.moveTo(0, y);
      ctx.lineTo(plot, y);
    }
    ctx.stroke();
    ctx.setLineDash([]);
    for (const hit of cursor.hits) {
      const marker = (hit.data as { marker?: Marker } | null)?.marker;
      if (marker) this.marker(ctx, marker, hit.x, hit.y, true);
    }
    const tag = (
      text: string,
      cx: number,
      cy: number,
      align: CanvasTextAlign,
    ) => {
      const width = ctx.measureText(text).width + 12;
      const left = align === "center" ? cx - width / 2 : cx;
      ctx.fillStyle = theme.border;
      ctx.fillRect(
        Math.max(0, Math.min(left, this.width - width)),
        cy - 9,
        width,
        18,
      );
      ctx.fillStyle = theme.text;
      ctx.textAlign = "left";
      ctx.fillText(
        text,
        Math.max(0, Math.min(left, this.width - width)) + 6,
        cy,
      );
    };
    tag(
      this.options.formatTime(cursor.t, "full"),
      x,
      bottom + TIME_HEIGHT / 2,
      "center",
    );
    if (laid && cursor.value !== null) {
      const format = laid.pane.format ?? this.formatter(laid);
      tag(format(cursor.value), plot + 1, this.pointer.y, "left");
    }
  }

  private locate(): Cursor | null {
    const p = this.pointer;
    if (
      !p ||
      p.x < 0 ||
      p.x > this.plotWidth() ||
      p.y > this.height - TIME_HEIGHT
    )
      return null;
    const u = this.uAt(p.x);
    const t = this.axis.toT(u);
    const laid = this.laid.find(
      (l) => p.y >= l.rect.top && p.y < l.rect.top + l.rect.height,
    );
    let index: number | null = null;
    const snap = this.content.snap;
    if (snap?.length) {
      const us = this.positions(snap);
      const starts = this.content.snapStarts
        ? this.positions(this.content.snapStarts)
        : null;
      const i = Math.min(us.length - 1, lower(us, u));
      const from = starts
        ? starts[i]
        : this.left(us, i, this.content.snapStep ?? 0);
      if (u > from - 1e-6 && u <= us[i] + 1e-6) index = i;
    }
    const hits: Hit[] = [];
    for (const line of this.verticalLines(laid?.pane)) {
      const x = this.xt(line.t);
      if (line.data !== undefined && Math.abs(x - p.x) <= 4)
        hits.push({ data: line.data, x, y: p.y });
    }
    let value: number | null = null;
    if (laid) {
      const strips = laid.pane.layers.find((l) => l.type === "strips");
      if (!strips)
        value =
          laid.max -
          ((p.y - laid.rect.top - laid.inset) /
            (laid.rect.height - laid.inset)) *
            (laid.max - laid.min);
      for (const layer of laid.pane.layers) {
        if (layer.type === "markers") {
          const edgeT = this.rightEdgeT();
          for (const m of layer.items) {
            if (m.data === undefined) continue;
            if (m.knownAt !== undefined && m.knownAt > edgeT) continue;
            const x = this.xt(m.t);
            if (Math.abs(x - p.x) > HIT + (m.size ?? 5)) continue;
            const y = this.y(laid, m.y);
            if (Math.abs(y - p.y) <= HIT + (m.size ?? 5))
              hits.push({ data: m.data, x, y });
          }
        } else if (layer.type === "boxes" || layer.type === "bands") {
          for (const box of layer.items) {
            if (box.data === undefined) continue;
            const x0 = this.xt(box.t0);
            const x1 = this.xt(box.t1);
            if (p.x < x0 - 2 || p.x > x1 + 2) continue;
            if ("y0" in box) {
              const y0 = this.y(laid, box.y0 as number);
              const y1 = this.y(laid, (box as { y1: number }).y1);
              if (p.y < Math.min(y0, y1) || p.y > Math.max(y0, y1)) continue;
            }
            hits.push({ data: box.data, x: p.x, y: p.y });
          }
        }
      }
    }
    // Reuse the cursor only when nothing it reports has changed, so a stationary pointer
    // still sees new content, a resized pane or a different value.
    const previous = this.cursor;
    const pane = laid?.pane.id ?? null;
    if (
      previous &&
      previous.x === p.x &&
      previous.y === p.y &&
      previous.index === index &&
      previous.t === t &&
      previous.pane === pane &&
      previous.value === value &&
      previous.hits.length === hits.length &&
      previous.hits.every((hit, i) => hit.data === hits[i].data)
    )
      return previous;
    return {
      t,
      index,
      x: p.x,
      y: p.y,
      pane,
      value,
      hits,
    };
  }

  // Interaction

  private local(event: MouseEvent) {
    const rect = this.top.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  }

  private separator(y: number) {
    for (let i = 0; i < this.laid.length - 1; i++) {
      const edge = this.laid[i].rect.top + this.laid[i].rect.height;
      if (Math.abs(y - edge) <= 4) return i;
    }
    return -1;
  }

  private zoom(factor: number, x: number, from = this.view) {
    const plotW = this.plotWidth();
    const clampedX = Math.max(0, Math.min(plotW, x));
    const anchor = from.u0 + (clampedX / plotW) * (from.u1 - from.u0);
    // Scale by the span the clamp allows, so the time under the pointer stays put at a limit.
    const span = from.u1 - from.u0;
    const allowed = this.clamp({ u0: 0, u1: span * factor });
    const k = (allowed.u1 - allowed.u0) / span;
    const next = {
      u0: anchor - (anchor - from.u0) * k,
      u1: anchor + (from.u1 - anchor) * k,
    };
    if (
      Math.abs(next.u0 - this.view.u0) < 1e-9 &&
      Math.abs(next.u1 - this.view.u1) < 1e-9
    )
      return;
    this.userView(next, factor <= 1 && next.u1 <= from.u1 + 1e-9);
  }

  private onDown = (event: PointerEvent) => {
    const p = this.local(event);
    // A synthetic or already-released pointer cannot be captured. Dragging still works.
    try {
      this.top.setPointerCapture(event.pointerId);
    } catch {
      /* not capturable */
    }
    this.touches.set(event.pointerId, p);
    if (this.touches.size === 2) {
      const [a, b] = [...this.touches.values()];
      this.pinch = {
        distance: Math.max(1, Math.abs(a.x - b.x)),
        view: this.getView(),
        center: (a.x + b.x) / 2,
      };
      this.drag = null;
      return;
    }
    if (event.button !== 0) return;
    const edge = this.separator(p.y);
    if (edge >= 0 && p.y < this.height - TIME_HEIGHT - 4)
      this.drag = {
        kind: "resize",
        index: edge,
        y: p.y,
        heights: this.laid.map((l) => l.rect.height),
      };
    else if (event.shiftKey)
      this.drag = { kind: "select", x: p.x, moved: false };
    else
      this.drag = {
        kind: "pan",
        x: p.x,
        y: p.y,
        view: this.getView(),
        moved: false,
      };
  };

  private onMove = (event: PointerEvent) => {
    const p = this.local(event);
    if (this.touches.has(event.pointerId)) this.touches.set(event.pointerId, p);
    if (this.pinch && this.touches.size === 2) {
      const [a, b] = [...this.touches.values()];
      const distance = Math.max(1, Math.abs(a.x - b.x));
      this.zoom(
        this.pinch.distance / distance,
        this.pinch.center,
        this.pinch.view,
      );
      return;
    }
    this.pointer = p;
    const drag = this.drag;
    if (!drag) {
      const edge =
        this.separator(p.y) >= 0 && p.y < this.height - TIME_HEIGHT - 4;
      this.top.style.cursor = edge ? "row-resize" : "crosshair";
    } else if (drag.kind === "pan") {
      if (Math.hypot(p.x - drag.x, p.y - drag.y) > 4) drag.moved = true;
      if (drag.moved) {
        const shift =
          ((drag.x - p.x) / this.plotWidth()) * (drag.view.u1 - drag.view.u0);
        this.top.style.cursor = "grabbing";
        this.userView({ u0: drag.view.u0 + shift, u1: drag.view.u1 + shift });
      }
    } else if (drag.kind === "select") {
      if (!drag.moved && Math.abs(p.x - drag.x) > 3) {
        drag.moved = true;
        this.options.onNavigate?.();
      }
    } else {
      const flexible = (i: number) => this.laid[i].pane.height === undefined;
      const upper = drag.index;
      const below = drag.index + 1;
      if (flexible(upper) && flexible(below)) {
        const both = drag.heights[upper] + drag.heights[below];
        const first = Math.max(
          MIN_PANE,
          Math.min(both - MIN_PANE, drag.heights[upper] + p.y - drag.y),
        );
        const heights = [...drag.heights];
        heights[upper] = first;
        heights[below] = both - first;
        this.laid.forEach((l, i) => {
          if (flexible(i)) this.weights[l.pane.id] = heights[i];
        });
        this.invalidate(true);
      }
    }
    this.invalidate(false);
  };

  private onUp = (event: PointerEvent) => {
    this.touches.delete(event.pointerId);
    if (this.touches.size < 2) this.pinch = null;
    const drag = this.drag;
    this.drag = null;
    this.top.style.cursor = "crosshair";
    if (!drag) return;
    // A cancelled gesture commits nothing.
    if (event.type === "pointercancel") return this.invalidate(false);
    const p = this.local(event);
    if (drag.kind === "resize") this.options.onWeights?.({ ...this.weights });
    else if (drag.kind === "select" && drag.moved) {
      const plotW = this.plotWidth();
      const x0 = Math.max(0, Math.min(plotW, Math.min(drag.x, p.x)));
      const x1 = Math.max(0, Math.min(plotW, Math.max(drag.x, p.x)));
      if (x1 - x0 <= 0) return this.invalidate(false);
      const a = this.uAt(x0);
      const b = this.uAt(x1);
      if (b < Math.min(1, Math.max(1, this.axis.total))) {
        return this.invalidate(false);
      }
      this.options.onNavigate?.();
      this.setView({ u0: a, u1: b }, true);
    } else if (!drag.moved && event.type === "pointerup") {
      this.pointer = p;
      const cursor = this.locate();
      if (cursor) this.options.onClick?.(cursor);
    }
    this.invalidate(false);
  };

  private onLeave = () => {
    if (this.drag) return;
    this.pointer = null;
    this.invalidate(false);
  };

  private onWheel = (event: WheelEvent) => {
    event.preventDefault();
    const p = this.local(event);
    const unit = event.deltaMode === 1 ? 16 : 1;
    if (!event.ctrlKey && Math.abs(event.deltaX) > Math.abs(event.deltaY)) {
      const shift =
        ((event.deltaX * unit) / this.plotWidth()) *
        (this.view.u1 - this.view.u0);
      this.userView({ u0: this.view.u0 + shift, u1: this.view.u1 + shift });
      return;
    }
    const delta = Math.max(-240, Math.min(240, event.deltaY * unit));
    this.zoom(Math.exp(delta * (event.ctrlKey ? 0.012 : 0.0022)), p.x);
  };

  private onDouble = (event: MouseEvent) => {
    this.pointer = this.local(event);
    const cursor = this.locate();
    if (cursor) this.options.onDoubleClick?.(cursor);
  };
}
