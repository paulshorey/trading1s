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

const READS_KEY = "trading1s.panel.reads.v1";
const MAX_RECORDS = 24;

export type ReadRequest = {
  chosen: string[];
  scope: "one" | "all";
  where: string;
  span: "play" | "check";
  entry: "next_open" | "close";
  revision: string;
};

type ReadRecord = {
  key: string;
  id: string;
  request: ReadRequest;
  /** "inflight" is persisted before sending so a reload mid-flight resumes as "failed".
   * "failed" is an unanswered read whose ID is reused on retry or identical re-request.
   * "uncached" is a delivered card whose payload hit storage quota: explicit recovery
   * reuses its ID, while a fresh confirmed read gets a new ID and logs a new look.
   * "done" keeps the delivered card payload in sessionStorage. */
  status: "inflight" | "failed" | "uncached" | "done";
  /** True once a card was delivered for this ID: preserved across recovery failures and
   * reloads so a fresh confirmed read allocates a new ID rather than reusing it. */
  delivered?: boolean;
  message?: string;
  card?: OutcomeCard;
  updatedAt: number;
};

type ConflictBanner = {
  product: string;
  revision: string;
  span: "play" | "check";
  message: string;
};

const requestKey = (req: ReadRequest) =>
  JSON.stringify([req.chosen, req.where, req.span, req.entry, req.revision]);

function loadRecords(): Map<string, ReadRecord> {
  try {
    const raw = sessionStorage.getItem(READS_KEY);
    if (!raw) return new Map();
    const parsed: unknown = JSON.parse(raw);
    if (Array.isArray(parsed)) {
      const result = new Map<string, ReadRecord>();
      for (const item of parsed) {
        if (
          typeof item === "object" &&
          item !== null &&
          typeof (item as ReadRecord).key === "string" &&
          typeof (item as ReadRecord).id === "string" &&
          typeof (item as ReadRecord).request?.where === "string"
        ) {
          const rec = item as ReadRecord;
          // A reload found an in-flight read whose old fetch is gone, or a completed read
          // whose card payload was dropped by a quota fallback: offer recovery with the
          // original ID so viewing it does not log a second look.
          if (rec.status === "inflight") {
            result.set(rec.key, {
              ...rec,
              status: rec.delivered ? "uncached" : "failed",
              message: rec.delivered
                ? "The card could not be cached in this tab: recover it to view without logging a new look."
                : "The previous read was interrupted before its answer arrived.",
            });
          } else if (rec.status === "done" && rec.card === undefined) {
            result.set(rec.key, {
              ...rec,
              status: "uncached",
              delivered: true,
              message:
                "The card could not be cached in this tab: recover it to view without logging a new look.",
            });
          } else {
            result.set(rec.key, rec);
          }
        }
      }
      return result;
    }
  } catch {
    // Unreadable or unavailable sessionStorage starts empty.
  }
  return new Map();
}

function saveRecords(records: Map<string, ReadRecord>): boolean {
  // Apply the size cap only to finished records; keep unresolved failed/in-flight reads
  // until delivery or terminal conflict so their read IDs are never lost to eviction.
  const finished = [...records.values()]
    .filter((r) => r.status === "done" || r.status === "uncached")
    .sort((a, b) => a.updatedAt - b.updatedAt);
  while (finished.length > MAX_RECORDS) {
    const drop = finished.shift();
    if (drop) records.delete(drop.key);
  }
  const write = (list: ReadRecord[]) => {
    if (list.length) sessionStorage.setItem(READS_KEY, JSON.stringify(list));
    else sessionStorage.removeItem(READS_KEY);
  };
  try {
    write([...records.values()]);
    return true;
  } catch {
    // If card payloads hit storage quota, drop the payloads and mark those completed
    // reads "uncached" so explicit recovery reuses their IDs while fresh checks still
    // allocate new IDs and count as new looks.
    try {
      const compact: ReadRecord[] = [...records.values()].map((r) =>
        r.status === "done"
          ? {
              ...r,
              status: "uncached",
              delivered: true,
              card: undefined,
              message:
                "The card could not be cached in this tab: recover it to view without logging a new look.",
            }
          : r,
      );
      write(compact);
      return true;
    } catch {
      return false;
    }
  }
}

/** One persisted store for all outcome reads above the sheet and product workspace, so
 * closing the sheet, switching products, running another read or refreshing loses neither
 * a read's ID nor its delivered card or recovery action. */
export type Reads = {
  records: Map<string, ReadRecord>;
  /** Terminal 409 banner held in memory; the conflicted record itself is deleted from
   * sessionStorage (shrinking storage, so it cannot hit quota or reopen on refresh). */
  conflicts: Map<string, ConflictBanner>;
  /** True while a read is in flight: one read at a time, so cards cannot cross. */
  pending: boolean;
  listeners: Set<() => void>;
};

export const newReads = (): Reads => ({
  records: loadRecords(),
  conflicts: new Map(),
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
  onStale,
  onClose,
}: {
  /** The drawn timeline: its revision must still be the panel's when a card is read. */
  timeline: PanelTimeline;
  product: string;
  products: string[];
  where: string;
  reads: Reads;
  onApply(where: string): void;
  /** The server reported the named product's panel revision was rebuilt. */
  onStale(product: string, revision: string): void;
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
  const mine = [...reads.records.values()].filter(
    (r) =>
      r.request.chosen[0] === product &&
      r.request.revision === timeline.revision,
  );
  const latestCard = mine
    .filter(
      (r) =>
        r.status === "done" &&
        r.card !== undefined &&
        applied !== "" &&
        writeClauses(readClauses(r.request.where)) === applied,
    )
    .sort((a, b) => b.updatedAt - a.updatedAt)[0];
  const card = latestCard?.card;
  const recoverable = mine
    .filter((r) => r.status === "failed" || r.status === "uncached")
    .sort((a, b) => b.updatedAt - a.updatedAt);
  const savedConflict = reads.conflicts.get(product);
  const conflict =
    savedConflict?.revision === timeline.revision ? savedConflict : undefined;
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

  const execute = (
    req: ReadRequest,
    reuseId?: string,
    wasDelivered = false,
  ) => {
    if (reads.pending) return;
    reads.pending = true;
    // Consume the check confirmation on submission; recovery uses Retry failed check.
    setChecking(false);
    // Clear any earlier terminal conflict banner for this product once a new read starts.
    reads.conflicts.delete(req.chosen[0]);
    // The chart shades the condition the card describes.
    if (req.where !== where) onApply(req.where);
    const key = requestKey(req);
    const existing = reads.records.get(key);
    const delivered = reuseId ? wasDelivered : false;
    const id =
      reuseId ??
      (existing && !existing.delivered && existing.status === "failed"
        ? existing.id
        : undefined) ??
      `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
    // Persist the request, ID and in-flight status before sending so a reload mid-flight
    // recovers the exact request and ID without logging a second look. The drawn product's
    // revision is pinned before logging; once logged, the server pins every requested
    // product's revision and the computed card digest. If tab storage cannot persist the
    // read ID at all, refuse before sending the POST so no unrecoverable look is logged.
    reads.records.set(key, {
      key,
      id,
      request: req,
      status: "inflight",
      delivered,
      updatedAt: Date.now(),
    });
    if (!saveRecords(reads.records)) {
      reads.records.set(key, {
        key,
        id,
        request: req,
        status: delivered ? "uncached" : "failed",
        delivered,
        message:
          "Could not save read recovery state in sessionStorage; free tab storage and retry.",
        updatedAt: Date.now(),
      });
      reads.pending = false;
      changed(reads);
      return;
    }
    changed(reads);
    panels
      .outcomes(req.chosen, req.where, req.span, req.entry, req.revision, id)
      .then((next) => {
        reads.records.set(key, {
          key,
          id,
          request: req,
          status: "done",
          delivered: true,
          card: next,
          updatedAt: Date.now(),
        });
        saveRecords(reads.records);
      })
      .catch((e: Error) => {
        // A 409 deletes the record from storage (strictly shrinking storage so quota
        // cannot preserve an old inflight entry across refresh) and shows an in-memory
        // conflict notice requiring explicit confirmation for any new read.
        const isConflict = e instanceof ApiError && e.status === 409;
        const rebuilt = isConflict && e.message.includes("was rebuilt");
        if (isConflict) {
          reads.records.delete(key);
          saveRecords(reads.records);
          reads.conflicts.set(req.chosen[0], {
            product: req.chosen[0],
            revision: req.revision,
            span: req.span,
            message: e.message,
          });
          if (rebuilt) onStale(req.chosen[0], req.revision);
        } else {
          reads.records.set(key, {
            key,
            id,
            request: req,
            status: delivered ? "uncached" : "failed",
            delivered,
            message: e.message,
            updatedAt: Date.now(),
          });
          saveRecords(reads.records);
        }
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

  const retryFailed = (rec: ReadRecord) => {
    const req = rec.request;
    setScope(req.scope);
    setEntry(req.entry);
    const parsed = readClauses(req.where);
    if (parsed.length) setClauses(parsed);
    execute(req, rec.id, Boolean(rec.delivered));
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
      {conflict && (
        <div className="failed-read">
          <p className="hint error">{conflict.message}</p>
          <p className="hint">
            Start a new{" "}
            {conflict.span === "check"
              ? "confirmed 2019–2022 check"
              : "2010–2018 read"}{" "}
            above if you want to log another look.
          </p>
        </div>
      )}
      {recoverable.map((rec) => (
        <div className="failed-read" key={rec.key}>
          <p className="hint error">{rec.message}</p>
          <div className="actions">
            <span className="hint">
              {rec.request.where} ·{" "}
              {rec.request.scope === "all"
                ? `All ${products.length} products`
                : rec.request.chosen[0]}{" "}
              ·{" "}
              {rec.request.entry === "close"
                ? "Enter at the close"
                : "Enter at next open"}
            </span>
            <span className="spacer" />
            <button disabled={busy} onClick={() => retryFailed(rec)}>
              {rec.status === "uncached" ? "View saved " : "Retry failed "}
              {rec.request.span === "check"
                ? "2019–2022 check"
                : "2010–2018 read"}
            </button>
          </div>
        </div>
      ))}
      {card && <Card key={card.look.number} card={card} />}
    </Sheet>
  );
}
