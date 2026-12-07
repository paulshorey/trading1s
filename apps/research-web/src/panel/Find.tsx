import { useEffect, useReducer, useState } from "react";
import { ApiError } from "@/api";
import { Panel as Sheet } from "@/signals/panels";
import {
  panels,
  type OutcomeCard,
  type OutcomePair,
  type PanelTimeline,
} from "@/panel/data";

const OPERATORS = [">", ">=", "<", "<=", "=", "!="] as const;
const MAX_CLAUSES = 8;
const CLAUSE = /^\s*([A-Za-z][A-Za-z0-9_]*)\s*(>=|<=|!=|>|<|=)\s*(\S+)\s*$/;

type Clause = { name: string; op: string; value: string };

/** Clauses of a condition's text; text that does not parse gives none. */
export function readClauses(text: string): Clause[] {
  const clauses: Clause[] = [];
  for (const part of text.split(";")) {
    if (!part.trim()) continue;
    const found = CLAUSE.exec(part);
    if (!found) return [];
    clauses.push({ name: found[1], op: found[2], value: found[3] });
  }
  return clauses;
}

/** The canonical text, as the server writes it back: `a > 1; b <= 2`. */
export function writeClauses(clauses: Clause[]) {
  return clauses
    .filter((c) => c.name && c.value.trim() !== "")
    .map((c) => `${c.name} ${c.op} ${Number(c.value)}`)
    .join("; ");
}

export const conditionNames = (text: string) => [
  ...new Set(readClauses(text).map((c) => c.name)),
];

const num = (v: number | null | undefined, digits = 3) =>
  v == null ? "—" : (v > 0 ? "+" : "") + v.toFixed(digits);
const share = (v: number | null | undefined) =>
  v == null ? "—" : `${(v * 100).toFixed(1)}%`;
const plusMinus = (
  v: number | null | undefined,
  se: number | null | undefined,
  show: (v: number | null | undefined) => string,
) =>
  v == null
    ? "—"
    : `${show(v)} ± ${se == null ? "—" : show(se).replace("+", "")}`;

function Rows({
  rows,
}: {
  rows: { key: string; label: string; pair: OutcomePair }[];
}) {
  return (
    <table className="grid outcome">
      <thead>
        <tr>
          <th></th>
          <th title="Decisions where it held, and their distinct dates">
            n · dates
          </th>
          <th title="Mean move in the horizon's volatility units, ± a standard error from resampling whole dates">
            mean ± se
          </th>
          <th title="The same for every decision where the condition was defined">
            all
          </th>
          <th title="Share of the moves that were not flat that rose, ± a standard error">
            up ± se
          </th>
          <th title="The same for every decision where the condition was defined">
            all
          </th>
          <th title="Share of moves of less than half a tick">flat</th>
          <th title="Round-trip cost in the same volatility units">cost</th>
          <th title="Forward volatility: the mean log of realized volatility over the horizon to the decision's volatility scale">
            fwd vol
          </th>
          <th title="The same for every decision where the condition was defined">
            all
          </th>
        </tr>
      </thead>
      <tbody>
        {rows.map(({ key, label, pair: { match, base } }) => (
          <tr key={key}>
            <th>{label}</th>
            <td>
              {match.rows.toLocaleString()} · {match.dates.toLocaleString()}
            </td>
            <td>{plusMinus(match.mean, match.mean_se, num)}</td>
            <td>{num(base.mean)}</td>
            <td>{plusMinus(match.up, match.up_se, share)}</td>
            <td>{share(base.up)}</td>
            <td>{share(match.flat)}</td>
            <td>{num(match.cost).replace("+", "")}</td>
            <td>{num(match.volatility)}</td>
            <td>{num(base.volatility)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Card({ card }: { card: OutcomeCard }) {
  const horizons = Object.keys(card.horizons)
    .map(Number)
    .sort((a, b) => a - b);
  const skipped = Object.entries(card.skipped);
  // Every horizon's breakdown came with the card, so choosing one is not another look.
  const [detail, setDetail] = useState(String(card.detail));
  const years = card.by_year[detail] ?? [];
  const byProduct = card.by_product[detail] ?? [];
  return (
    <section className="outcome-card" aria-label="What followed">
      <h3>
        What followed · {card.years}
        {card.span === "check" && <span className="checked"> · check</span>}
      </h3>
      <p className="hint">
        <b>{card.condition}</b> held at {card.matches.toLocaleString()} of{" "}
        {card.decisions.toLocaleString()} decisions (every {card.every}th
        minute) on {card.dates.toLocaleString()} dates, in{" "}
        {card.products.join(" ")}. Entry at the {card.entry.replace("_", " ")}.{" "}
        {card.note}
      </p>
      {skipped.length > 0 && (
        <p className="hint">
          Left out:{" "}
          {skipped
            .map(([p, names]) => `${p} (no ${names.join(", ")})`)
            .join("; ")}
          .
        </p>
      )}
      <Rows
        rows={horizons.map((h) => ({
          key: String(h),
          label: `${h} min`,
          pair: card.horizons[String(h)],
        }))}
      />
      <div className="actions">
        <h3>By year and product</h3>
        <span className="spacer" />
        <select
          aria-label="Breakdown horizon"
          value={detail}
          onChange={(e) => setDetail(e.target.value)}
        >
          {horizons.map((h) => (
            <option key={h} value={String(h)}>
              {h} min
            </option>
          ))}
        </select>
      </div>
      <Rows
        rows={years.map(({ year, ...pair }) => ({
          key: String(year),
          label: String(year),
          pair,
        }))}
      />
      {byProduct.length > 1 && (
        <Rows
          rows={byProduct.map(({ product, ...pair }) => ({
            key: product,
            label: product,
            pair,
          }))}
        />
      )}
      <p className="hint look">
        Look {card.look.number} in the log. This condition:{" "}
        {card.look.condition_looks} look
        {card.look.condition_looks === 1 ? "" : "s"},{" "}
        {card.look.condition_checks} check
        {card.look.condition_checks === 1 ? "" : "s"}. The standard errors
        describe one look; across many looks, some differences from all
        decisions will appear by chance.
      </p>
    </section>
  );
}

const UNANSWERED_KEY = "trading1s.panel.unanswered.v1";
const ATTEMPTS_KEY = "trading1s.panel.attempts.v1";
const MAX_UNANSWERED = 32;

export type ReadRequest = {
  chosen: string[];
  scope: "one" | "all";
  where: string;
  span: "play" | "check";
  entry: "next_open" | "close";
  revision: string;
};

type Attempt = {
  id: string;
  request: ReadRequest;
  /** "inflight" is persisted before sending so a reload mid-flight resumes as "failed".
   * "conflict" (409) retires the read ID and requires an explicitly confirmed new read. */
  status: "inflight" | "failed" | "conflict";
  message?: string;
};

function loadUnanswered(): Map<string, string> {
  try {
    const raw = sessionStorage.getItem(UNANSWERED_KEY);
    if (!raw) return new Map();
    const parsed: unknown = JSON.parse(raw);
    if (Array.isArray(parsed))
      return new Map(
        parsed.filter(
          (entry): entry is [string, string] =>
            Array.isArray(entry) &&
            entry.length === 2 &&
            typeof entry[0] === "string" &&
            typeof entry[1] === "string",
        ),
      );
  } catch {
    // Unreadable or unavailable sessionStorage starts empty.
  }
  return new Map();
}

function saveUnanswered(unanswered: Map<string, string>) {
  while (unanswered.size > MAX_UNANSWERED) {
    const oldest = unanswered.keys().next().value;
    if (oldest === undefined) break;
    unanswered.delete(oldest);
  }
  try {
    if (unanswered.size)
      sessionStorage.setItem(UNANSWERED_KEY, JSON.stringify([...unanswered]));
    else sessionStorage.removeItem(UNANSWERED_KEY);
  } catch {
    // Ignore storage quota or privacy-mode errors.
  }
}

function loadAttempts(): Map<string, Attempt> {
  try {
    const raw = sessionStorage.getItem(ATTEMPTS_KEY);
    if (!raw) return new Map();
    const parsed: unknown = JSON.parse(raw);
    if (Array.isArray(parsed)) {
      const result = new Map<string, Attempt>();
      for (const entry of parsed) {
        if (
          Array.isArray(entry) &&
          entry.length === 2 &&
          typeof entry[0] === "string" &&
          typeof entry[1] === "object" &&
          entry[1] !== null &&
          typeof (entry[1] as Attempt).id === "string" &&
          typeof (entry[1] as Attempt).request?.where === "string"
        ) {
          const item = entry[1] as Attempt;
          // A reload found an in-flight read whose old fetch is gone: offer recovery.
          result.set(
            entry[0],
            item.status === "inflight"
              ? {
                  ...item,
                  status: "failed",
                  message:
                    "The previous read was interrupted before its answer arrived.",
                }
              : item,
          );
        }
      }
      return result;
    }
  } catch {
    // Unreadable or unavailable sessionStorage starts empty.
  }
  return new Map();
}

function saveAttempts(attempts: Map<string, Attempt>) {
  try {
    if (attempts.size)
      sessionStorage.setItem(ATTEMPTS_KEY, JSON.stringify([...attempts]));
    else sessionStorage.removeItem(ATTEMPTS_KEY);
  } catch {
    // Ignore storage quota or privacy-mode errors.
  }
}

/** Outcome reads, kept above the sheet and the product's workspace, so closing the sheet,
 * switching products or refreshing loses neither a read's ID nor its result or recovery. */
export type Reads = {
  /** Read IDs by request, persisted in sessionStorage until the card arrives: a retry
   * after a lost answer or refresh reuses the ID and is not logged twice. */
  unanswered: Map<string, string>;
  /** The last card delivered for each product, bound to its revision and condition. */
  cards: Map<
    string,
    { revision: string; condition: string; card: OutcomeCard }
  >;
  /** The latest unfinished or failed attempt for each product, persisted before send so
   * closing, switching or refreshing mid-flight can recover the exact request and ID. */
  attempts: Map<string, Attempt>;
  /** True while a read is in flight: one read at a time, so cards cannot cross. */
  pending: boolean;
  listeners: Set<() => void>;
};

export const newReads = (): Reads => ({
  unanswered: loadUnanswered(),
  cards: new Map(),
  attempts: loadAttempts(),
  pending: false,
  listeners: new Set(),
});

const changed = (reads: Reads) => reads.listeners.forEach((f) => f());

function useReads(reads: Reads) {
  const [, redraw] = useReducer((n: number) => n + 1, 0);
  useEffect(() => {
    reads.listeners.add(redraw);
    return () => {
      reads.listeners.delete(redraw);
    };
  }, [reads]);
}

export function FindSheet({
  timeline,
  product,
  products,
  where,
  reads,
  onApply,
  onClose,
}: {
  /** The drawn timeline: its revision must still be the panel's when a card is read. */
  timeline: PanelTimeline;
  product: string;
  products: string[];
  where: string;
  reads: Reads;
  onApply(where: string): void;
  onClose(): void;
}) {
  const [clauses, setClauses] = useState<Clause[]>(() => {
    const found = readClauses(where);
    return found.length ? found : [{ name: "mom_60", op: ">", value: "0" }];
  });
  const [scope, setScope] = useState<"one" | "all">("one");
  const [entry, setEntry] = useState<"next_open" | "close">("next_open");
  useReads(reads);
  const busy = reads.pending;
  const applied = writeClauses(readClauses(where));
  const savedCard = reads.cards.get(product);
  const card =
    savedCard?.revision === timeline.revision &&
    savedCard.condition === applied &&
    applied !== ""
      ? savedCard.card
      : undefined;
  const savedAttempt = reads.attempts.get(product);
  const failed =
    savedAttempt?.request.revision === timeline.revision &&
    savedAttempt.status !== "inflight"
      ? savedAttempt
      : undefined;
  const [checking, setChecking] = useState(false);
  const known = new Set(timeline.features.map(([name]) => name));
  const families = new Map<string, string[]>();
  for (const [name, , , family] of timeline.features)
    families.set(family, [...(families.get(family) ?? []), name]);
  const text = writeClauses(clauses);
  const invalid = clauses.some(
    (c) =>
      !known.has(c.name) ||
      !Number.isFinite(Number(c.value)) ||
      c.value.trim() === "",
  );
  const edit = (i: number, patch: Partial<Clause>) =>
    setClauses(clauses.map((c, j) => (i === j ? { ...c, ...patch } : c)));

  const execute = (req: ReadRequest, reuseId?: string) => {
    if (reads.pending) return;
    reads.pending = true;
    // Consume the check confirmation on submission; recovery uses Retry failed check.
    setChecking(false);
    // The chart shades the condition the card describes.
    if (req.where !== where) onApply(req.where);
    const key = JSON.stringify([
      req.chosen,
      req.where,
      req.span,
      req.entry,
      req.revision,
    ]);
    // Persist the request, ID and in-flight status before sending so a refresh mid-flight
    // recovers the exact request and ID without logging a second look.
    const { unanswered, attempts } = reads;
    const id =
      reuseId ??
      unanswered.get(key) ??
      `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
    unanswered.set(key, id);
    saveUnanswered(unanswered);
    attempts.set(req.chosen[0], { id, request: req, status: "inflight" });
    saveAttempts(attempts);
    changed(reads);
    panels
      .outcomes(req.chosen, req.where, req.span, req.entry, req.revision, id)
      .then((next) => {
        if (unanswered.get(key) === id) {
          unanswered.delete(key);
          saveUnanswered(unanswered);
        }
        if (attempts.get(req.chosen[0])?.id === id) {
          attempts.delete(req.chosen[0]);
          saveAttempts(attempts);
        }
        reads.cards.set(req.chosen[0], {
          revision: req.revision,
          condition: writeClauses(readClauses(req.where)),
          card: next,
        });
      })
      .catch((e: Error) => {
        // A 409 retires the read ID and the retry button: the user must confirm a new read.
        // Any other failure may have followed a logged look, so the ID and retry stay.
        const conflict = e instanceof ApiError && e.status === 409;
        if (conflict && unanswered.get(key) === id) {
          unanswered.delete(key);
          saveUnanswered(unanswered);
        }
        attempts.set(req.chosen[0], {
          id,
          request: req,
          status: conflict ? "conflict" : "failed",
          message: e.message,
        });
        saveAttempts(attempts);
      })
      .finally(() => {
        reads.pending = false;
        changed(reads);
      });
  };

  const read = (span: "play" | "check") =>
    execute({
      chosen: scope === "one" ? [product] : [product, ...products],
      scope,
      where: text,
      span,
      entry,
      revision: timeline.revision,
    });

  const retryFailed = () => {
    if (!failed || failed.status !== "failed") return;
    const req = failed.request;
    setScope(req.scope);
    setEntry(req.entry);
    const parsed = readClauses(req.where);
    if (parsed.length) setClauses(parsed);
    execute(req, failed.id);
  };

  return (
    <Sheet title="Find where" wide onClose={onClose}>
      <p className="hint">
        Shade the minutes where every clause held. A minute where an input is
        unknown is outside the condition. Step between stretches with ◀ ▶ or
        the , and . keys.
      </p>
      {clauses.map((clause, i) => (
        <div className="clause" key={i}>
          <select
            aria-label={`Input of clause ${i + 1}`}
            value={clause.name}
            onChange={(e) => edit(i, { name: e.target.value })}
          >
            {!known.has(clause.name) && (
              <option value={clause.name}>{clause.name} (not in panel)</option>
            )}
            {[...families].map(([family, names]) => (
              <optgroup key={family} label={family}>
                {names.map((name) => (
                  <option key={name}>{name}</option>
                ))}
              </optgroup>
            ))}
          </select>
          <select
            aria-label={`Operator of clause ${i + 1}`}
            value={clause.op}
            onChange={(e) => edit(i, { op: e.target.value })}
          >
            {OPERATORS.map((op) => (
              <option key={op}>{op}</option>
            ))}
          </select>
          <input
            aria-label={`Value of clause ${i + 1}`}
            inputMode="decimal"
            value={clause.value}
            onChange={(e) => edit(i, { value: e.target.value })}
          />
          <button
            className="icon"
            aria-label={`Remove clause ${i + 1}`}
            disabled={clauses.length === 1}
            onClick={() => setClauses(clauses.filter((_, j) => j !== i))}
          >
            ✕
          </button>
        </div>
      ))}
      <div className="actions">
        <button
          disabled={clauses.length >= MAX_CLAUSES}
          onClick={() =>
            setClauses([
              ...clauses,
              { name: clauses.at(-1)!.name, op: ">", value: "0" },
            ])
          }
        >
          And…
        </button>
        <span className="spacer" />
        <button disabled={!where} onClick={() => onApply("")}>
          Clear
        </button>
        <button
          className="primary"
          disabled={invalid}
          onClick={() => onApply(text)}
        >
          Shade
        </button>
      </div>
      <p className="hint">
        <code>{text || "—"}</code>
      </p>

      <h3>What followed</h3>
      <p className="hint">
        Reading outcomes is a look, and every look is logged with a running
        count. The play years are 2010 to 2018, with any outcome that ends in
        2019 left out.
      </p>
      <div className="actions">
        <select
          aria-label="Products"
          value={scope}
          onChange={(e) => setScope(e.target.value as "one" | "all")}
        >
          <option value="one">{product}</option>
          <option value="all">All {products.length} products</option>
        </select>
        <select
          aria-label="Entry"
          value={entry}
          onChange={(e) => setEntry(e.target.value as "next_open" | "close")}
        >
          <option value="next_open">Enter at next open</option>
          <option value="close">Enter at the close</option>
        </select>
        <span className="spacer" />
        <button disabled={invalid || busy} onClick={() => read("play")}>
          Show 2010–2018
        </button>
      </div>
      <div className="actions">
        <span className="spacer" />
        {!checking ? (
          <button disabled={invalid || busy} onClick={() => setChecking(true)}>
            Check 2019–2022…
          </button>
        ) : (
          <>
            <button onClick={() => setChecking(false)}>Cancel</button>
            <button
              className="warn"
              disabled={invalid || busy}
              onClick={() => read("check")}
            >
              Read 2019–2022
            </button>
          </>
        )}
      </div>
      {checking && (
        <p className="hint check-note">
          Read the check years once you have settled on a condition in the play
          years. They are logged as a check of this condition. They already
          informed the stored screens and models, so a check is a development
          comparison, not an independent test.
        </p>
      )}
      {busy && <p className="hint">Reading…</p>}
      {failed && (
        <div className="failed-read">
          <p className="hint error">{failed.message}</p>
          {failed.status === "failed" ? (
            <div className="actions">
              <span className="hint">
                {failed.request.where} ·{" "}
                {failed.request.scope === "all"
                  ? `All ${products.length} products`
                  : failed.request.chosen[0]}{" "}
                ·{" "}
                {failed.request.entry === "close"
                  ? "Enter at the close"
                  : "Enter at next open"}
              </span>
              <span className="spacer" />
              <button disabled={busy} onClick={retryFailed}>
                Retry failed{" "}
                {failed.request.span === "check"
                  ? "2019–2022 check"
                  : "2010–2018 read"}
              </button>
            </div>
          ) : (
            <p className="hint">
              Start a new{" "}
              {failed.request.span === "check"
                ? "confirmed 2019–2022 check"
                : "2010–2018 read"}{" "}
              above if you want to log another look.
            </p>
          )}
        </div>
      )}
      {card && <Card key={card.look.number} card={card} />}
    </Sheet>
  );
}
