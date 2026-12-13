/** A scheduled interval in UTC seconds. Closures between spans take no room on the axis. */
export type Span = { start: number; end: number; label: string; key?: string };

export type TimeTick = { u: number; label: string; major: boolean };

const INTRADAY = [
  1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400, 21600,
  43200,
];
const SESSIONS = [1, 2, 5, 10, 20, 40, 60, 120, 250, 500, 1000, 2000];

/**
 * Maps UTC seconds to trading seconds: the scheduled time elapsed since the first span opened.
 * A time inside a closure maps to the boundary it follows.
 */
export class TradingAxis {
  readonly offsets: number[] = [];
  readonly total: number;

  constructor(readonly spans: Span[]) {
    let total = 0;
    for (const span of spans) {
      this.offsets.push(total);
      total += span.end - span.start;
    }
    this.total = total;
  }

  /** The span holding `t`, or the next one after it. */
  indexOf(t: number): number {
    let lo = 0;
    let hi = this.spans.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (this.spans[mid].end < t) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  indexAt(u: number): number {
    let lo = 0;
    let hi = this.spans.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (this.offsets[mid] <= u) lo = mid;
      else hi = mid - 1;
    }
    return lo;
  }

  toU(t: number): number {
    if (!this.spans.length) return 0;
    const i = this.indexOf(t);
    const span = this.spans[i];
    return this.offsets[i] + Math.max(0, Math.min(t, span.end) - span.start);
  }

  toT(u: number): number {
    if (!this.spans.length) return 0;
    const i = this.indexAt(Math.max(0, u));
    const span = this.spans[i];
    return (
      span.start +
      Math.max(0, Math.min(u - this.offsets[i], span.end - span.start))
    );
  }

  /**
   * Last completed scheduled second at or before axis coordinate `u`.
   * Handles fractional coordinates and compressed session closures consistently
   * across chart rendering and persisted Explorer/Snapshot/Tag bounds.
   */
  causalEnd(u: number): number {
    if (!this.spans.length) return 0;
    const clamped = Math.max(0, Math.min(this.total, u));
    const i = this.indexAt(clamped);
    const offset = clamped - this.offsets[i];
    if (offset < 1 && i > 0) {
      let j = i - 1;
      while (j > 0 && this.spans[j].end <= this.spans[j].start) j -= 1;
      return this.spans[j].end;
    }
    const span = this.spans[i];
    return span.start + Math.floor(Math.min(offset, span.end - span.start));
  }

  ticks(
    u0: number,
    u1: number,
    width: number,
    format: (t: number, kind: "time" | "seconds" | "date") => string,
  ): TimeTick[] {
    const result: TimeTick[] = [];
    if (!this.spans.length || u1 <= u0) return result;
    const scale = width / (u1 - u0);
    const first = this.indexAt(Math.max(0, u0));
    const last = this.indexAt(Math.min(this.total, u1));
    const step = INTRADAY.find((s) => s * scale >= 84);
    if (step) {
      let previous = "";
      for (let i = first; i <= last; i++) {
        const span = this.spans[i];
        const from = Math.max(span.start, this.toT(u0));
        const to = Math.min(span.end, this.toT(u1));
        for (let t = Math.ceil(from / step) * step; t <= to; t += step) {
          const day = format(t, "date");
          const major = day !== previous;
          previous = day;
          result.push({
            u: this.offsets[i] + t - span.start,
            label: major ? day : format(t, step < 60 ? "seconds" : "time"),
            major,
          });
        }
      }
      return result;
    }
    const average = this.total / this.spans.length;
    const every =
      SESSIONS.find((k) => k * average * scale >= 72) ?? SESSIONS.at(-1)!;
    for (let i = Math.ceil(first / every) * every; i <= last; i += every)
      result.push({
        u: this.offsets[i],
        label: this.spans[i].label,
        major: true,
      });
    return result;
  }
}
