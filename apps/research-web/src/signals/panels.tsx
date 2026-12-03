import { useEffect, useMemo, useRef, useState } from "react";
import type { Cursor } from "@lib/research-charts";
import {
  signals,
  type EventsData,
  type Run,
  type Selection,
  type Timeline,
  type Trades,
  type WindowData,
} from "@/signals/data";
import {
  compact,
  dollars,
  duration,
  fixed,
  levelName,
  title,
  ZONES,
  type TimeKind,
} from "@/signals/format";
import {
  DOWN,
  EVENT_COLORS,
  eventShown,
  EXTRA_PANES,
  FRAME_COLORS,
  lowerBound,
  short,
  STRIP_GROUPS,
  UP,
  type ExtraPane,
  type Hover,
  type Settings,
  type StripGroup,
} from "@/signals/panes";
import { useStore, type Store } from "@/signals/store";

type Format = (t: number, kind: TimeKind) => string;

export function Panel({
  title: heading,
  side = "right",
  onClose,
  children,
  wide,
}: {
  title: string;
  side?: "left" | "right";
  wide?: boolean;
  onClose(): void;
  children: React.ReactNode;
}) {
  return (
    <aside
      className={`panel ${side}${wide ? " wide" : ""}`}
      aria-label={heading}
    >
      <header>
        <h2>{heading}</h2>
        <button
          className="icon"
          onClick={onClose}
          aria-label={`Close ${heading}`}
        >
          ✕
        </button>
      </header>
      <div className="panel-body">{children}</div>
    </aside>
  );
}

function Check({
  checked,
  onChange,
  children,
  color,
  disabled,
  hint,
}: {
  checked: boolean;
  onChange(value: boolean): void;
  children: React.ReactNode;
  color?: string;
  disabled?: boolean;
  hint?: string;
}) {
  return (
    <label className="check" title={hint} aria-disabled={disabled}>
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      {color && <i style={{ background: color }} />}
      <span>{children}</span>
    </label>
  );
}

export function LayersPanel({
  settings,
  change,
  timeline,
  events,
  notes,
  structure,
  onClose,
}: {
  settings: Settings;
  change(patch: Partial<Settings>): void;
  timeline: Timeline;
  events: EventsData | null;
  notes: string[];
  structure: boolean;
  onClose(): void;
}) {
  const frames = timeline.frames.map((f) => f.name);
  const categories = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const event of events?.events ?? []) {
      const category = events!.types[event[1]]?.category ?? "other";
      counts[category] = (counts[category] ?? 0) + 1;
    }
    return Object.entries(counts).sort();
  }, [events]);
  const needsStructure = new Set([
    "breach",
    "invalidated",
    "eligible",
    "distance",
    "rsi_change",
  ]);
  const toggle = (list: boolean[], i: number) =>
    list.map((v, k) => (k === i ? !v : v));
  return (
    <Panel title="Layers" onClose={onClose}>
      {notes.length > 0 && (
        <ul className="notes">
          {notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      )}
      <section>
        <h3>On price</h3>
        <table className="matrix">
          <thead>
            <tr>
              <th />
              {frames.map((name, i) => (
                <th key={name}>
                  <i style={{ background: FRAME_COLORS[i] }} />
                  {short(name)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            <tr>
              <th title="Confirmed pivot highs and lows at the extreme, with a dotted lead to the confirming close">
                Pivots
              </th>
              {frames.map((name, i) => (
                <td key={name}>
                  <input
                    type="checkbox"
                    aria-label={`${name} pivots`}
                    checked={settings.pivots[i]}
                    onChange={() =>
                      change({ pivots: toggle(settings.pivots, i) })
                    }
                  />
                </td>
              ))}
            </tr>
            <tr>
              <th title="The most recently confirmed high and low: the levels the close is compared with">
                Confirmed levels
              </th>
              {frames.map((name, i) => (
                <td key={name}>
                  <input
                    type="checkbox"
                    aria-label={`${name} confirmed levels`}
                    checked={settings.levels[i]}
                    onChange={() =>
                      change({ levels: toggle(settings.levels, i) })
                    }
                  />
                </td>
              ))}
            </tr>
            <tr>
              <th title="Shade higher-high/higher-low runs and lower-high/lower-low runs. Amber marks a latched invalidation.">
                Trend shading
              </th>
              {frames.map((name, i) => (
                <td key={name}>
                  <input
                    type="radio"
                    name="trend"
                    aria-label={`${name} trend shading`}
                    checked={settings.trend === i}
                    onClick={() =>
                      change({ trend: settings.trend === i ? null : i })
                    }
                    onChange={() => undefined}
                  />
                </td>
              ))}
            </tr>
          </tbody>
        </table>
        <Check
          checked={settings.sessions}
          onChange={(sessions) => change({ sessions })}
        >
          Session opens
        </Check>
      </section>
      <section>
        <h3>Panes</h3>
        <Check
          checked={settings.volume}
          onChange={(volume) => change({ volume })}
        >
          Volume
        </Check>
        <div className="choice" role="radiogroup" aria-label="RSI panes">
          <span>RSI</span>
          {(["split", "combined", "off"] as const).map((mode) => (
            <button
              key={mode}
              role="radio"
              aria-checked={settings.rsi === mode}
              onClick={() => change({ rsi: mode })}
            >
              {mode === "split"
                ? "Three panes"
                : mode === "combined"
                  ? "One pane"
                  : "Hidden"}
            </button>
          ))}
        </div>
        <Check
          checked={settings.rsiFit}
          onChange={(rsiFit) => change({ rsiFit })}
        >
          Fit RSI to the visible values
        </Check>
        {(Object.keys(EXTRA_PANES) as ExtraPane[]).map((id) => (
          <Check
            key={id}
            checked={settings.panes[id]}
            disabled={needsStructure.has(id) && !structure}
            hint={
              needsStructure.has(id) && !structure
                ? "Published with decision structure only"
                : undefined
            }
            onChange={(on) =>
              change({ panes: { ...settings.panes, [id]: on } })
            }
          >
            {EXTRA_PANES[id]}
          </Check>
        ))}
      </section>
      <section>
        <h3>Model input strips</h3>
        <p className="hint">
          One row per timeframe. Green is +1, red is −1, grey is 0 and a blank
          is a missing value.
        </p>
        {(Object.keys(STRIP_GROUPS) as StripGroup[]).map((id) => (
          <Check
            key={id}
            checked={settings.strips[id]}
            disabled={needsStructure.has(id) && !structure}
            hint={
              needsStructure.has(id) && !structure
                ? "Published with decision structure only"
                : undefined
            }
            onChange={(on) =>
              change({ strips: { ...settings.strips, [id]: on } })
            }
          >
            {STRIP_GROUPS[id]}
          </Check>
        ))}
      </section>
      <section>
        <h3>Trades</h3>
        <Check
          checked={settings.trades}
          onChange={(trades) => change({ trades })}
        >
          Entries and exits
        </Check>
        <Check
          checked={settings.brackets}
          onChange={(brackets) => change({ brackets })}
        >
          Stop and target boxes
        </Check>
        <Check
          checked={settings.equity}
          onChange={(equity) => change({ equity })}
        >
          Cumulative net P&amp;L pane
        </Check>
      </section>
      <section>
        <h3>Calendar events in range</h3>
        {categories.length === 0 && (
          <p className="hint">No occurrences in the loaded range.</p>
        )}
        {categories.map(([category, count]) => (
          <Check
            key={category}
            color={EVENT_COLORS[category] ?? "#5d6b76"}
            checked={eventShown(settings, category)}
            onChange={(on) =>
              change({ events: { ...settings.events, [category]: on } })
            }
          >
            {title(category)} <small>{count}</small>
          </Check>
        ))}
      </section>
      <section>
        <h3>Display</h3>
        <label className="field">
          Time zone
          <select
            value={settings.zone}
            onChange={(e) => change({ zone: e.target.value })}
          >
            {ZONES.map(([id, name]) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <Check
          checked={settings.inspector}
          onChange={(inspector) => change({ inspector })}
        >
          Model input inspector
        </Check>
      </section>
    </Panel>
  );
}

const ROW = 26;

export function TradesPanel({
  runs,
  run,
  variant,
  trades,
  error,
  loading,
  selected,
  format,
  inRange,
  onRun,
  onSelect,
  viewStart,
  onClose,
}: {
  viewStart: number;
  runs: Run[];
  run: string;
  variant: string;
  trades: Trades | null;
  error?: string;
  loading: boolean;
  selected: number | null;
  format: Format;
  inRange(t: number): boolean;
  onRun(run: string, variant: string): void;
  onSelect(index: number): void;
  onClose(): void;
}) {
  const [filter, setFilter] = useState<
    "all" | "wins" | "losses" | "long" | "short"
  >("all");
  const [scroll, setScroll] = useState(0);
  const list = useRef<HTMLDivElement>(null);
  const current = runs.find((r) => r.id === run);
  const rows = useMemo(() => {
    if (!trades) return [];
    const all = trades.entry.map((_, i) => i);
    if (filter === "wins") return all.filter((i) => trades.net[i] > 0);
    if (filter === "losses") return all.filter((i) => trades.net[i] <= 0);
    if (filter === "long") return all.filter((i) => trades.side[i] > 0);
    if (filter === "short") return all.filter((i) => trades.side[i] < 0);
    return all;
  }, [trades, filter]);
  const stats = useMemo(() => {
    if (!trades) return null;
    const net = rows.reduce((sum, i) => sum + trades.net[i], 0);
    const gross = rows.reduce((sum, i) => sum + trades.gross[i], 0);
    const wins = rows.filter((i) => trades.net[i] > 0).length;
    return { net, gross, wins };
  }, [trades, rows]);
  // Open the ledger at the first trade on screen.
  const opened = useRef<Trades | null>(null);
  useEffect(() => {
    if (
      !trades ||
      !list.current ||
      opened.current === trades ||
      selected !== null
    )
      return;
    opened.current = trades;
    const at = rows.findIndex((i) => trades.entry[i] >= viewStart);
    if (at > 0) list.current.scrollTop = at * ROW;
  }, [trades, rows, viewStart, selected]);
  useEffect(() => {
    if (selected === null || !list.current) return;
    const at = rows.indexOf(selected);
    if (at < 0) return;
    const top = at * ROW;
    const box = list.current;
    if (top < box.scrollTop || top > box.scrollTop + box.clientHeight - ROW)
      box.scrollTop = Math.max(0, top - box.clientHeight / 2);
  }, [selected, rows]);
  const first = Math.max(0, Math.floor(scroll / ROW) - 8);
  const shown = rows.slice(first, first + 60);
  const families = [...new Set(runs.map((r) => r.family))];
  return (
    <Panel title="Simulated trades" onClose={onClose} wide>
      <label className="field">
        Run
        <select
          value={run}
          onChange={(e) => {
            const next = runs.find((r) => r.id === e.target.value);
            onRun(
              e.target.value,
              next ? (Object.keys(next.variants)[0] ?? "") : "",
            );
          }}
        >
          <option value="">None</option>
          {families.map((family) => (
            <optgroup key={family} label={family}>
              {runs
                .filter((r) => r.family === family)
                .map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.id.slice(0, 8)} · {r.span[0]?.slice(0, 4)}
                    {r.span[1] &&
                    r.span[1].slice(0, 4) !== r.span[0]?.slice(0, 4)
                      ? "–" + r.span[1].slice(0, 4)
                      : ""}
                    {r.assumptions
                      ? ` · ${r.assumptions.slippage_ticks}t slip, $${(r.assumptions.fee_cents / 100).toFixed(2)} fee`
                      : ""}
                    {` · ${Object.keys(r.variants).length} portfolios`}
                  </option>
                ))}
            </optgroup>
          ))}
        </select>
      </label>
      {current && (
        <label className="field">
          Portfolio
          <select value={variant} onChange={(e) => onRun(run, e.target.value)}>
            {Object.entries(current.variants).map(([name, v]) => (
              <option key={name} value={name}>
                {name} · {v.trades.toLocaleString()} trades ·{" "}
                {dollars(v.net_cents / 100)}
              </option>
            ))}
          </select>
        </label>
      )}
      {current?.assumptions && (
        <p className="hint">
          Assumed fills: {current.assumptions.latency_seconds}s latency,{" "}
          {current.assumptions.slippage_ticks} adverse tick, $
          {(current.assumptions.fee_cents / 100).toFixed(2)} per fill, stop{" "}
          {current.assumptions.stop_ticks} ticks, target{" "}
          {current.assumptions.target_ticks} ticks,{" "}
          {duration(current.assumptions.hold_seconds)} hold. An OHLC bar cannot
          establish a fill.
        </p>
      )}
      {Array.isArray(current?.inputs) && (
        <p className="hint">Inputs: {current.inputs.join(", ")}</p>
      )}
      {!run && (
        <p className="hint">
          Choose a published simulator run to draw its ledger on the chart.
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {loading && (
        <p className="hint" role="status">
          Loading the ledger…
        </p>
      )}
      {trades && stats && (
        <>
          <div className="stats">
            <div>
              <b>{rows.length.toLocaleString()}</b> trades
            </div>
            <div>
              <b>
                {rows.length
                  ? ((stats.wins / rows.length) * 100).toFixed(1)
                  : "—"}
                %
              </b>{" "}
              net wins
            </div>
            <div>
              <b>{dollars(stats.gross)}</b> gross
            </div>
            <div>
              <b>{dollars(stats.net)}</b> net
            </div>
          </div>
          <div className="choice" role="radiogroup" aria-label="Trade filter">
            {(["all", "wins", "losses", "long", "short"] as const).map((f) => (
              <button
                key={f}
                role="radio"
                aria-checked={filter === f}
                onClick={() => setFilter(f)}
              >
                {f}
              </button>
            ))}
          </div>
          <div className="trade-head">
            <span>Entry</span>
            <span>Side</span>
            <span>Entry → exit</span>
            <span>Exit</span>
            <span>Net</span>
          </div>
          <div
            className="trade-list"
            ref={list}
            onScroll={(e) => setScroll(e.currentTarget.scrollTop)}
          >
            <div style={{ height: rows.length * ROW, position: "relative" }}>
              {shown.map((i, k) => (
                <button
                  key={i}
                  className="trade-row"
                  aria-current={selected === i}
                  disabled={!inRange(trades.entry[i])}
                  title={
                    inRange(trades.entry[i])
                      ? "Show on chart"
                      : "Outside the published chart sessions"
                  }
                  style={{ top: (first + k) * ROW }}
                  onClick={() => onSelect(i)}
                >
                  <span>{format(trades.entry[i], "full").slice(5, 19)}</span>
                  <span style={{ color: trades.side[i] > 0 ? UP : DOWN }}>
                    {trades.side[i] > 0 ? "▲ long" : "▼ short"}
                  </span>
                  <span>
                    {trades.entry_price[i]} → {trades.exit_price[i]}
                  </span>
                  <span>{trades.reason[i]}</span>
                  <span className={trades.net[i] > 0 ? "gain" : "loss"}>
                    {dollars(trades.net[i])}
                  </span>
                </button>
              ))}
            </div>
          </div>
        </>
      )}
    </Panel>
  );
}

function Cell({
  value,
  digits,
  polar,
}: {
  value: number | null | undefined;
  digits: number;
  polar?: boolean;
}) {
  if (value == null) return <td className="none">—</td>;
  return (
    <td>
      {polar && value !== 0 && (
        <i style={{ background: value > 0 ? UP : DOWN }} />
      )}
      {Number.isInteger(value) && digits > 1 ? value : value.toFixed(digits)}
    </td>
  );
}

const POLAR = /class|trend|agree|direction|agreement/;

export function Inspector({
  cursor,
  pinned,
  data,
  timeline,
  format,
  onClose,
}: {
  cursor: Store<Cursor | null>;
  pinned: number | null;
  data: WindowData | null;
  timeline: Timeline;
  format: Format;
  onClose(): void;
}) {
  const live = useStore(cursor);
  const side = useRef<"left" | "right">("left");
  if (!data?.t.length) return null;
  let index = live?.index ?? null;
  if (pinned !== null) {
    // Only the pinned decision itself, never a later bucket standing in for it.
    const at = lowerBound(data.t, pinned);
    index = at < data.t.length && data.t[at] === pinned ? at : null;
  }
  // Stay out of the way: sit on the side of the chart the pointer is not on.
  if (live && pinned === null) {
    if (live.x < window.innerWidth * 0.4) side.current = "right";
    else if (live.x > window.innerWidth * 0.6) side.current = "left";
  }
  // A cursor from the previous payload can briefly outlive it.
  if (index === null || index >= data.t.length) return null;
  const frames = timeline.frames.map((f) => f.name);
  const fields = [
    ...new Set(
      timeline.structure.map(([name]) =>
        name.replace(/^(fast|middle|slow)_/, ""),
      ),
    ),
  ];
  const units = Object.fromEntries(
    timeline.structure.map(([name, unit]) => [
      name.replace(/^(fast|middle|slow)_/, ""),
      unit,
    ]),
  );
  return (
    <aside
      className={`inspector ${side.current}`}
      aria-label="Model inputs at the cursor"
    >
      <header>
        <h2>Model inputs {pinned !== null && <em>pinned</em>}</h2>
        <button className="icon" onClick={onClose} aria-label="Hide inspector">
          ✕
        </button>
      </header>
      {
        <div className="inspector-body">
          <p className="stamp">
            {format(data.t[index], "full")}
            <small>
              {" "}
              · decision second closing a {levelName(data.step)} bucket
            </small>
          </p>
          <dl className="pairs">
            <dt>Open</dt>
            <dd>{data.o?.[index] ?? "—"}</dd>
            <dt>High</dt>
            <dd>{data.h?.[index] ?? "—"}</dd>
            <dt>Low</dt>
            <dd>{data.l?.[index] ?? "—"}</dd>
            <dt>Close</dt>
            <dd>{data.c?.[index] ?? "—"}</dd>
            <dt>Volume</dt>
            <dd>{compact(data.v?.[index])}</dd>
            <dt>Coverage</dt>
            <dd>
              {
                ["printed", "known, no prints", "unknown"][
                  data.quality?.[index] ?? 0
                ]
              }
            </dd>
            {data.eligible && (
              <>
                <dt>Eligible</dt>
                <dd>
                  {data.eligible[index] == null
                    ? "—"
                    : data.eligible[index]
                      ? "yes"
                      : "no"}
                </dd>
              </>
            )}
          </dl>
          <h3>
            Clocks <small>seconds</small>
          </h3>
          <dl className="pairs">
            {timeline.clocks.map(([name]) => (
              <span key={name} style={{ display: "contents" }}>
                <dt>{title(name)}</dt>
                <dd>{duration(data.clocks?.[name]?.[index])}</dd>
              </span>
            ))}
          </dl>
          <h3>
            Delivery features{" "}
            <small>as of each frame’s last completed emission</small>
          </h3>
          <table className="grid">
            <thead>
              <tr>
                <th>Input</th>
                <th>Unit</th>
                {frames.map((name, i) => (
                  <th key={name}>
                    <i style={{ background: FRAME_COLORS[i] }} />
                    {short(name)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {timeline.features.map(([name, unit]) => (
                <tr key={name}>
                  <th>{name}</th>
                  <td className="unit">{unit}</td>
                  {frames.map((f) => (
                    <Cell
                      key={f}
                      value={data.frames[f]?.[name]?.[index!]}
                      digits={name === "rsi" ? 2 : 3}
                      polar={POLAR.test(name)}
                    />
                  ))}
                </tr>
              ))}
              <tr className="derived">
                <th title="Raw ATR in price units, kept for audit. Not a model input.">
                  atr (audit)
                </th>
                <td className="unit">price</td>
                {frames.map((f) => (
                  <Cell
                    key={f}
                    value={data.frames[f]?.atr?.[index!]}
                    digits={3}
                  />
                ))}
              </tr>
              <tr className="derived">
                <th title="Seconds since the sampled emission completed">
                  emission age
                </th>
                <td className="unit">seconds</td>
                {frames.map((f) => (
                  <Cell
                    key={f}
                    value={data.frames[f]?.age?.[index!]}
                    digits={0}
                  />
                ))}
              </tr>
            </tbody>
          </table>
          <h3>
            Decision structure{" "}
            <small>
              {data.structure
                ? "training columns"
                : "not published for this delivery"}
            </small>
          </h3>
          {data.structure && (
            <table className="grid">
              <thead>
                <tr>
                  <th>Input</th>
                  <th>Unit</th>
                  {["fast", "middle", "slow"].map((name, i) => (
                    <th key={name}>
                      <i style={{ background: FRAME_COLORS[i] }} />
                      {name}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {fields.map((field) => (
                  <tr key={field}>
                    <th>{field}</th>
                    <td className="unit">{units[field]}</td>
                    {["fast", "middle", "slow"].map((name) => (
                      <Cell
                        key={name}
                        value={data.structure![`${name}_${field}`]?.[index!]}
                        digits={3}
                        polar={POLAR.test(field)}
                      />
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      }
    </aside>
  );
}

export function HoverCard({
  cursor,
  trades,
  events,
  format,
}: {
  cursor: Store<Cursor | null>;
  trades: Trades | null;
  events: EventsData | null;
  format: Format;
}) {
  const live = useStore(cursor);
  if (!live?.hits.length) return null;
  const seen = new Set<string>();
  const cards: React.ReactNode[] = [];
  for (const hit of live.hits) {
    const hover = hit.data as Hover;
    if (hover.kind === "pivot") {
      const [confirmed, extreme, side, level, cls, threshold] = hover.pivot;
      const key = `p${hover.frame}${hover.series}${confirmed}${side}`;
      if (seen.has(key)) continue;
      seen.add(key);
      cards.push(
        <div key={key}>
          <b>
            {short(hover.frame)} {hover.series === "rsi" ? "RSI" : "price"}{" "}
            pivot {side > 0 ? "high" : "low"}
          </b>
          <dl className="pairs">
            <dt>Level</dt>
            <dd>{level}</dd>
            <dt>Extreme</dt>
            <dd>{format(extreme, "full")}</dd>
            <dt>Confirmed</dt>
            <dd>
              {format(confirmed, "full")}{" "}
              <small>(+{duration(confirmed - extreme)})</small>
            </dd>
            <dt>Against prior</dt>
            <dd>
              {cls === 2
                ? "undetermined"
                : cls > 0
                  ? "higher"
                  : cls < 0
                    ? "lower"
                    : "equal"}
            </dd>
            <dt>Reversal threshold</dt>
            <dd>{fixed(threshold, 3)}</dd>
          </dl>
        </div>,
      );
    } else if (hover.kind === "trade" && trades) {
      const i = hover.index;
      const key = "t" + i;
      if (seen.has(key)) continue;
      seen.add(key);
      cards.push(
        <div key={key}>
          <b>
            {trades.side[i] > 0 ? "Long" : "Short"} {trades.symbol[i]} ·{" "}
            {trades.variant}
          </b>
          <dl className="pairs">
            <dt>Signal</dt>
            <dd>{format(trades.signal[i], "full")}</dd>
            <dt>Entry</dt>
            <dd>
              {trades.entry_price[i]}{" "}
              <small>ref {trades.entry_reference[i]}</small> at{" "}
              {format(trades.entry[i], "seconds")}
            </dd>
            <dt>Exit</dt>
            <dd>
              {trades.exit_price[i]}{" "}
              <small>ref {trades.exit_reference[i]}</small> at{" "}
              {format(trades.exit[i], "seconds")}
            </dd>
            <dt>Reason</dt>
            <dd>
              {trades.reason[i]} ({trades.phase[i]})
              {trades.ambiguous[i] ? " · ambiguous" : ""}
            </dd>
            <dt>Held</dt>
            <dd>{duration(trades.exit[i] - trades.entry[i])}</dd>
            <dt>Gross / net</dt>
            <dd>
              {dollars(trades.gross[i])} /{" "}
              <span className={trades.net[i] > 0 ? "gain" : "loss"}>
                {dollars(trades.net[i])}
              </span>
            </dd>
          </dl>
          <small>Assumed fill. Click to select.</small>
        </div>,
      );
    } else if (hover.kind === "event") {
      const [at, name, status, local] = hover.event;
      const type = events?.types[name];
      cards.push(
        <div key={"e" + name + at}>
          <b>{title(name)}</b>
          {type && <p>{type.description}</p>}
          <dl className="pairs">
            <dt>Time</dt>
            <dd>{format(at, "full")}</dd>
            <dt>Local</dt>
            <dd>
              {local.replace("T", " ")} {type?.zone}
            </dd>
            <dt>Category</dt>
            <dd>
              {title(type?.category ?? "")} · {status}
            </dd>
          </dl>
        </div>,
      );
    } else if (hover.kind === "roll") {
      cards.push(
        <div key={"r" + hover.day}>
          <b>Front roll on {hover.day}</b>
          <p>
            {hover.from} → {hover.to}. Prices are each contract’s own, with no
            back-adjustment.
          </p>
        </div>,
      );
    } else if (hover.kind === "session" && live.hits.length === 1) {
      cards.push(
        <div key={"s" + hover.day}>
          <b>Session open</b>
          <p>Trade date {hover.day}</p>
        </div>,
      );
    }
  }
  if (!cards.length) return null;
  const right = live.x > window.innerWidth * 0.55;
  return (
    <div
      className="hover-card"
      role="tooltip"
      style={{
        top: Math.min(live.y + 16, window.innerHeight - 220),
        ...(right
          ? { right: window.innerWidth - live.x + 16 }
          : { left: live.x + 16 }),
      }}
    >
      {cards.slice(0, 3)}
    </div>
  );
}

export function SessionPanel({
  product,
  day,
  format,
  onClose,
}: {
  product: string;
  day: string;
  format: Format;
  onClose(): void;
}) {
  const [state, setState] = useState<{
    day: string;
    data?: Selection;
    error?: string;
  }>();
  useEffect(() => {
    const controller = new AbortController();
    signals
      .session(product, day, controller.signal)
      .then((data) => setState({ day, data }))
      .catch(
        (e: Error) =>
          controller.signal.aborted || setState({ day, error: e.message }),
      );
    return () => controller.abort();
  }, [product, day]);
  const data = state?.day === day ? state.data : undefined;
  return (
    <Panel title={`Session ${day}`} onClose={onClose} wide>
      {state?.error && (
        <p className="error" role="alert">
          {state.error}
        </p>
      )}
      {!data && !state?.error && (
        <p className="hint" role="status">
          Loading…
        </p>
      )}
      {data && (
        <>
          <dl className="pairs">
            <dt>Front</dt>
            <dd>
              {data.front ?? "none selected"}{" "}
              <small>({data.selection.reason})</small>
            </dd>
            <dt>Tick</dt>
            <dd>{data.tick}</dd>
            {data.segments.map(([open, close], i) => (
              <span key={open} style={{ display: "contents" }}>
                <dt>Segment {i + 1}</dt>
                <dd>
                  {format(open, "full")} → {format(close, "full")}
                </dd>
              </span>
            ))}
            <dt>Decision structure</dt>
            <dd>{data.structure ? "published" : "not published"}</dd>
            <dt>Native source</dt>
            <dd className="hash">{data.source_manifest.slice(0, 16)}…</dd>
            <dt>Feature schema</dt>
            <dd className="hash">{data.feature_schema.slice(0, 16)}…</dd>
          </dl>
          <h3>
            Front candidates{" "}
            <small>ranked on the previous completed session</small>
          </h3>
          <table className="grid">
            <thead>
              <tr>
                <th>Outright</th>
                <th>Delivery</th>
                <th>Prior volume</th>
                <th>This session</th>
                <th>Decision</th>
              </tr>
            </thead>
            <tbody>
              {[...(data.selection.candidates ?? [])]
                .sort((a, b) => b.prior_volume - a.prior_volume)
                .map((c) => (
                  <tr
                    key={c.symbol}
                    className={c.symbol === data.front ? "chosen" : undefined}
                  >
                    <th>{c.symbol}</th>
                    <td>{c.delivery.slice(0, 7)}</td>
                    <td>{c.prior_volume.toLocaleString()}</td>
                    <td>{(data.volumes[c.symbol] ?? 0).toLocaleString()}</td>
                    <td className="reason">{c.reason.replaceAll("_", " ")}</td>
                  </tr>
                ))}
            </tbody>
          </table>
        </>
      )}
    </Panel>
  );
}

/** Shown over an empty chart: the session has no selected front, so offer its outrights. */
export function NoFront({
  product,
  day,
  onPick,
}: {
  product: string;
  day: string;
  onPick(symbol: string): void;
}) {
  const [state, setState] = useState<{ day: string; data: Selection }>();
  useEffect(() => {
    const controller = new AbortController();
    signals
      .session(product, day, controller.signal)
      .then((data) => setState({ day, data }))
      .catch(() => undefined);
    return () => controller.abort();
  }, [product, day]);
  const data = state?.day === day ? state.data : undefined;
  const volumes = data?.volumes ?? {};
  const names = [...(data?.contracts ?? [])].sort(
    (a, b) => (volumes[b] ?? 0) - (volumes[a] ?? 0),
  );
  return (
    <div className="empty" role="status">
      <h2>No front contract was selected for {day}</h2>
      <p>
        {data
          ? `Selection: ${data.selection.reason.replaceAll("_", " ")}. `
          : ""}
        Open an outright to see its bars and features.
      </p>
      <div>
        {names.slice(0, 12).map((name) => (
          <button key={name} onClick={() => onPick(name)}>
            {name}
            <small>{compact(volumes[name] ?? 0)}</small>
          </button>
        ))}
      </div>
      <small>
        Numbers are each outright’s volume in this session, known only
        afterwards.
      </small>
    </div>
  );
}

export function Help({ onClose }: { onClose(): void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    dialog.current?.showModal();
  }, []);
  return (
    <dialog
      ref={dialog}
      className="help"
      onClose={onClose}
      onClick={(e) => e.target === dialog.current && onClose()}
    >
      <header>
        <h2>Reading the chart</h2>
        <button className="icon" onClick={onClose} aria-label="Close help">
          ✕
        </button>
      </header>
      <div className="help-body">
        <section>
          <h3>What is drawn</h3>
          <p>
            Candles aggregate native one-second bars into display buckets. A
            bucket without a print is left empty and is never filled forward.
            Every other series is sampled at the bucket’s final decision second,
            as of each timeframe’s last completed emission, so nothing on screen
            uses a later bar. The time axis counts scheduled trading seconds:
            closures take no room and a thin line marks each session open.
          </p>
          <p>
            <i style={{ background: FRAME_COLORS[0] }} /> 1m@1s &nbsp;
            <i style={{ background: FRAME_COLORS[1] }} /> 10m@10s &nbsp;
            <i style={{ background: FRAME_COLORS[2] }} /> 1h@1m &nbsp;
            <i style={{ background: UP }} /> up / +1 &nbsp;
            <i style={{ background: DOWN }} /> down / −1
          </p>
        </section>
        <section>
          <h3>Structure</h3>
          <p>
            ▼ marks a confirmed pivot high and ▲ a pivot low at its extreme. The
            dotted lead ends at the close that confirmed it, which is the first
            second the model could know. HH, LH, HL and LL compare each pivot
            with the previous one on its side. Stepped lines are the most
            recently confirmed levels. Shading shows the chosen timeframe’s
            trend, and amber shows a latched invalidation. RSI pivots sit at the
            detector’s 60-emission mean, not the raw RSI.
          </p>
        </section>
        <section>
          <h3>Trades and events</h3>
          <p>
            A white triangle is an assumed entry, a cross the exit, and the line
            between them is green for a net win. Boxes show the stop and target.
            A hollow diamond is the signal second. Dotted vertical lines are
            reference-calendar occurrences. At wide ranges only the rarest event
            types are drawn.
          </p>
        </section>
        <section>
          <h3>Moving around</h3>
          <table className="keys">
            <tbody>
              <tr>
                <th>Drag</th>
                <td>Pan</td>
                <th>Scroll</th>
                <td>Zoom at the cursor</td>
              </tr>
              <tr>
                <th>Shift + drag</th>
                <td>Zoom to a range</td>
                <th>Double-click</th>
                <td>Fit that session</td>
              </tr>
              <tr>
                <th>← →</th>
                <td>Pan</td>
                <th>↑ ↓</th>
                <td>Zoom</td>
              </tr>
              <tr>
                <th>[ ]</th>
                <td>Previous or next session</td>
                <th>, .</th>
                <td>Previous or next trade</td>
              </tr>
              <tr>
                <th>F</th>
                <td>Fit the session</td>
                <th>A</th>
                <td>All history</td>
              </tr>
              <tr>
                <th>L · T · I · S</th>
                <td>Layers, trades, inspector, session</td>
                <th>Esc</th>
                <td>Close a panel</td>
              </tr>
              <tr>
                <th>Click</th>
                <td>Pin the inspector, or select a trade</td>
                <th>Pane edge</th>
                <td>Drag to resize</td>
              </tr>
            </tbody>
          </table>
        </section>
      </div>
    </dialog>
  );
}
