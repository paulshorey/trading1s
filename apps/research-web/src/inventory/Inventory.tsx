import { PageLayout } from "@/PageLayout";
import { Fragment, useEffect, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import { api } from "@/api";
import { unitName } from "@/units";
import "@/inventory/inventory.css";

/** A statistic is null when too few observations defined it. */
type Cell = {
  ic: number | null;
  se: number | null;
  passed: boolean;
  eras: Record<string, number | null>;
  products: Record<string, number | null>;
};
type Input = {
  name: string;
  unit: string;
  description: string;
  family: string;
  products: string[];
  /** Entry price, then label such as `fwd_60`. */
  screen: Record<string, Record<string, Cell>>;
};
type Rule = {
  id: string;
  name: string;
  layer: string;
  sample: string;
  note: string;
  definition: string;
  guide: string;
  state: string;
  /** `on` rules enter the `combine` study's search; `off` rules are listed only. */
  switch: "on" | "off";
  kind: string;
  family?: string;
  inputs?: string[];
  /** Variant, trades or decisions, result. */
  results: [string, number | null, string][];
};
type InventoryData = {
  products: string[];
  /** The products with rows to chart. */
  charted: string[];
  panels: Record<
    string,
    { panel: string; start: string; end: string; rows: number }
  >;
  inputs: Input[];
  /** The products whose panels the screen reads together. */
  screened: string[];
  labels: { name: string; description: string; unit: string }[];
  screens: Record<
    string,
    { declared: string; sampling: string; pairs_tested: number; passed: number }
  >;
  frames: string[];
  engine: {
    name: string;
    unit: string;
    kind: string;
    description: string;
    per: string;
  }[];
  rules: Rule[];
  models: { name: string; forecasts: string; result: string; use: string }[];
};

const HORIZONS = [5, 15, 60, 240];
const STATES: Record<string, string> = {
  lost: "Lost money",
  failed: "Failed its screen",
  base: "No edge alone",
  passed: "Passed its screen",
  unconfirmed: "Failed its robustness check",
};
const signed = (v: number | null, digits = 3) =>
  v == null
    ? "not defined"
    : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(digits);

/** A correlation as a tinted cell: green above zero, red below, stronger when larger. */
function Value({ cell, full }: { cell?: Cell; full: number }) {
  if (!cell) return <td className="none">·</td>;
  const detail = [
    `${signed(cell.ic)} (se ${cell.se == null ? "not defined" : cell.se.toFixed(4)})${cell.passed ? ", passed" : ""}`,
    ...Object.entries(cell.eras).map(([k, v]) => `${k}: ${signed(v)}`),
    ...Object.entries(cell.products).map(([k, v]) => `${k}: ${signed(v)}`),
  ].join("\n");
  // Too few observations to define the pooled value. Its eras and products may still be.
  if (cell.ic == null)
    return (
      <td className="none" title={detail}>
        n/a
      </td>
    );
  const strength = Math.min(1, Math.abs(cell.ic) / full);
  const tint = cell.ic >= 0 ? "0, 168, 136" : "235, 98, 99";
  return (
    <td
      className={cell.passed ? "value passed" : "value"}
      style={{
        background: `rgba(${tint}, ${(0.08 + 0.5 * strength).toFixed(2)})`,
      }}
      title={detail}
    >
      {signed(cell.ic)}
    </td>
  );
}

function Inputs({ data }: { data: InventoryData }) {
  const entries = Object.keys(data.screens);
  const [entry, setEntry] = useState(entries[0] ?? "");
  const [find, setFind] = useState("");
  const [only, setOnly] = useState(false);
  const [product, setProduct] = useState(
    data.charted.includes("NQ") ? "NQ" : data.charted[0],
  );
  const text = find.trim().toLowerCase();
  const groups = useMemo(() => {
    const found = new Map<string, Input[]>();
    for (const input of data.inputs) {
      if (
        text &&
        !(input.name + " " + input.description).toLowerCase().includes(text)
      )
        continue;
      if (
        only &&
        !Object.values(input.screen[entry] ?? {}).some((c) => c.passed)
      )
        continue;
      found.set(input.family, [...(found.get(input.family) ?? []), input]);
    }
    return [...found];
  }, [data, text, only, entry]);
  const screen = data.screens[entry];
  // A panel without rows still has its dates, and the chart is offered only with rows.
  const coverage = data.panels[product ?? data.products[0]];
  return (
    <section id="inputs">
      <h2>
        Panel inputs <small>{data.inputs.length}</small>
      </h2>
      <p className="lede">
        One row per scheduled minute of the front contract, for{" "}
        {data.products.join(", ")}, {coverage?.start} to {coverage?.end}. Each
        cell is a rank correlation with what followed: the move (direction) and
        the volatility over the next 5, 15, 60 and 240 minutes. Negative
        direction means the input points against the next move. Outlined cells
        passed the declared screen. A dot means the input is not in every
        screened panel, so the screen did not read it. Hover a cell for eras and
        products. These are exploration results on development data, without
        fills.
      </p>
      <div className="controls">
        <input
          type="search"
          placeholder="Find an input"
          aria-label="Find an input"
          value={find}
          onChange={(e) => setFind(e.target.value)}
        />
        <label>
          <input
            type="checkbox"
            checked={only}
            onChange={(e) => setOnly(e.target.checked)}
          />{" "}
          Only inputs that passed
        </label>
        {entries.length > 1 && (
          <label>
            Priced at{" "}
            <select value={entry} onChange={(e) => setEntry(e.target.value)}>
              {entries.map((name) => (
                <option key={name} value={name}>
                  {name === "next_open" ? "the next open" : "the close"}
                </option>
              ))}
            </select>
          </label>
        )}
        {data.charted.length > 0 && (
          <label>
            Open charts on{" "}
            <select
              value={product}
              onChange={(e) => setProduct(e.target.value)}
            >
              {data.charted.map((name) => (
                <option key={name}>{name}</option>
              ))}
            </select>
          </label>
        )}
      </div>
      {screen ? (
        <p className="declared">
          Screen declared before reading: {screen.declared.replace(/\s+/g, " ")}{" "}
          Sampled {screen.sampling}. {screen.passed} of {screen.pairs_tested}{" "}
          pairs passed.
        </p>
      ) : (
        <p className="declared">
          No stored screen matches the current panels and code. Run{" "}
          <code>
            uv run research study screen {data.screened.join(" ")} --entry
            next_open
          </code>
          .
        </p>
      )}
      <div className="wrap">
        <table>
          <thead>
            <tr>
              <th rowSpan={2}>Input</th>
              <th rowSpan={2}>Measures</th>
              <th rowSpan={2}>Unit</th>
              <th colSpan={4}>Direction, next minutes</th>
              <th colSpan={4}>Volatility, next minutes</th>
              <th rowSpan={2}>Panels</th>
            </tr>
            <tr>
              {[...HORIZONS, ...HORIZONS].map((h, i) => (
                <th key={i} className="num">
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {groups.map(([family, inputs]) => (
              <Fragment key={family}>
                <tr className="family">
                  <th colSpan={12}>{family}</th>
                </tr>
                {inputs.map((input) => {
                  const cells = input.screen[entry] ?? {};
                  const has =
                    product !== undefined && input.products.includes(product);
                  return (
                    <tr key={input.name}>
                      <th>
                        {has ? (
                          <a
                            href={`/panel/?archive=1#p=${product}&c=${input.name}`}
                            title="Open in the chart"
                          >
                            {input.name}
                          </a>
                        ) : (
                          input.name
                        )}
                      </th>
                      <td>{input.description}</td>
                      <td className="unit">{unitName(input.unit)}</td>
                      {HORIZONS.map((h) => (
                        <Value
                          key={"f" + h}
                          cell={cells[`fwd_${h}`]}
                          full={0.05}
                        />
                      ))}
                      {HORIZONS.map((h) => (
                        <Value
                          key={"v" + h}
                          cell={cells[`lvol_${h}`]}
                          full={0.7}
                        />
                      ))}
                      <td className="unit">
                        {input.products.length === data.products.length
                          ? "all"
                          : input.products.join(" ")}
                      </td>
                    </tr>
                  );
                })}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function App() {
  const [data, setData] = useState<InventoryData>();
  const [error, setError] = useState("");
  useEffect(() => {
    api<InventoryData>("inventory").then(setData, (e: Error) =>
      setError(
        e.message === "Resource not found"
          ? "The research API is older than this page. Restart it (pnpm dev, or uv run research serve)."
          : e.message,
      ),
    );
  }, []);
  return (
    <PageLayout
      notice={
        error ? (
          <p role="alert">{error}</p>
        ) : !data ? (
          <p role="status">Loading the inventory…</p>
        ) : null
      }
      navigation={
        <>
          <a className="site-brand" href="/">
            T<span>1S</span> Inventory
          </a>
          <a href="#inputs">Panel inputs</a>
          <a href="#rules">Rules</a>
          <a href="#models">Models</a>
          <a href="#engine">Engine signals</a>
          <a href="#labels">Outcomes</a>
          <a className="go" href="/panel/?archive=1">
            Panel explorer →
          </a>
          <a className="go" href="/signals/?archive=1">
            Signal explorer →
          </a>
        </>
      }
    >
      <div className="page">
        {data && (
          <>
            <Inputs data={data} />

            <section id="rules">
              <h2>
                Rules <small>{data.rules.length}</small>
              </h2>
              <p className="lede">
                Every rule tried so far, on development data, from the registry
                in <code>rules.py</code>. No rule has earned its cost in a test
                that models fills. A rule that failed its robustness check stays
                on record, switched off, and is not a candidate for
                certification. How to switch rules and run comparisons:{" "}
                <code>docs/project/rules.md</code>.
              </p>
              <div className="cards">
                {data.rules
                  .filter((rule) => !rule.inputs)
                  .map((rule) => (
                    <article key={rule.id} className={`card ${rule.state}`}>
                      <h3>
                        {rule.name}{" "}
                        <em className={rule.state}>
                          {STATES[rule.state] ?? rule.state}
                        </em>
                      </h3>
                      <p className="meta">
                        {rule.layer === "engine"
                          ? "Engine, with assumed fills"
                          : "Panel, without fills"}{" "}
                        · {rule.sample}
                      </p>
                      <p>{rule.definition}</p>
                      <table className="results">
                        <tbody>
                          {rule.results.map(([variant, count, result]) => (
                            <tr key={variant}>
                              <th>{variant}</th>
                              <td className="num">
                                {count === null ? "" : count.toLocaleString()}
                              </td>
                              <td>{result}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                      <p className="meta">
                        {rule.note}. Switch {rule.switch}. Guide:{" "}
                        <code>{rule.guide}</code>
                      </p>
                    </article>
                  ))}
              </div>
              <h3 id="side-rules">
                Side rules for the combine search{" "}
                <small>
                  {
                    data.rules.filter((r) => r.inputs && r.switch === "on")
                      .length
                  }{" "}
                  on
                </small>
              </h3>
              <p className="lede">
                Each gives a long, short or no side at a decision. The{" "}
                <code>combine</code> study searches the rules that are on, alone
                and in agreeing pairs and triples, against a noise band. A
                rule's state changes only when a run's outcome is recorded in{" "}
                <code>rules.py</code>.
              </p>
              <div className="wrap">
                <table className="sides">
                  <thead>
                    <tr>
                      <th>Switch</th>
                      <th>State</th>
                      <th>Rule</th>
                      <th>Inputs</th>
                      <th>Side</th>
                      <th>Results</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.rules
                      .filter((rule) => rule.inputs)
                      .map((rule) => (
                        <tr key={rule.id}>
                          <td>{rule.switch}</td>
                          <td>
                            {rule.state === "candidate"
                              ? "No result yet"
                              : (STATES[rule.state] ?? rule.state)}
                          </td>
                          <th>
                            {rule.name} <code>{rule.id}</code>
                          </th>
                          <td>
                            <code>{rule.inputs?.join(", ")}</code>
                          </td>
                          <td>{rule.definition}</td>
                          <td>
                            {rule.results.length ? (
                              <ul className="side-results">
                                {rule.results.map(
                                  ([variant, count, result]) => (
                                    <li key={variant}>
                                      <strong>{variant}</strong>
                                      {count !== null
                                        ? ` (${count.toLocaleString()})`
                                        : ""}
                                      : {result}
                                    </li>
                                  ),
                                )}
                              </ul>
                            ) : (
                              <span className="none">·</span>
                            )}
                          </td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
            </section>

            <section id="models">
              <h2>
                Models <small>{data.models.length}</small>
              </h2>
              <p className="lede">
                One untuned gradient-boosting configuration, fitted on the panel
                and tested on 2015 to 2022, each year by a model trained on the
                earlier years.
              </p>
              <div className="wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Model</th>
                      <th>Forecasts</th>
                      <th>Out of sample</th>
                      <th>Use</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.models.map((model) => (
                      <tr key={model.name}>
                        <th>{model.name}</th>
                        <td>{model.forecasts}</td>
                        <td>{model.result}</td>
                        <td>{model.use}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            <section id="engine">
              <h2>
                Engine inputs and signals <small>{data.engine.length}</small>
              </h2>
              <p className="lede">
                Computed every second on each delivery, for the timeframes{" "}
                {data.frames.join(", ")}. Published for GC 2021 and a few
                fixture dates, and drawn in the{" "}
                <a href="/signals/?archive=1">signal explorer</a>. They have
                been tested only as the fixed rules above. No model has been
                fitted on them.
              </p>
              <div className="wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Name</th>
                      <th>Kind</th>
                      <th>Measures</th>
                      <th>Unit</th>
                      <th>Per</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.engine.map((item) => (
                      <tr key={item.name}>
                        <th>{item.name}</th>
                        <td>{item.kind}</td>
                        <td>{item.description}</td>
                        <td className="unit">{unitName(item.unit)}</td>
                        <td className="unit">{item.per}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            <section id="labels">
              <h2>
                Outcomes <small>{data.labels.length}</small>
              </h2>
              <p className="lede">
                Labels measure what happened after a decision. They score an
                idea and never enter a model as an input.
              </p>
              <div className="wrap">
                <table>
                  <tbody>
                    {data.labels.map((label) => (
                      <tr key={label.name}>
                        <th>{label.name}</th>
                        <td>{unitName(label.unit)}</td>
                        <td>{label.description}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        )}
      </div>
    </PageLayout>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
