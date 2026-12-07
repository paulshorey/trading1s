import { Panel as Sheet } from "@/signals/panels";
import type { StudySettings } from "@/panel/content";
import type { BracketTrace, PanelStudy, VolatilityTrace } from "@/panel/data";

function formatStudyLabel(item: PanelStudy): string {
  const o = item.options;
  const h = o.horizon != null ? `${o.horizon}m` : "";
  const fit =
    item.products.length > 1
      ? `${item.products.length} prod`
      : (item.products[0] ?? "");
  const digest = item.summary_sha256.slice(0, 7);
  if (item.study === "bracket") {
    const cost =
      o.cost_model === "spread" ? "spread (conf. stress)" : o.cost_model;
    const parts = [h, o.entry, o.stops, cost, fit].filter(Boolean);
    return `${parts.join(" · ")} (${digest})`;
  }
  const r2 =
    typeof item.headline.r2_model === "number"
      ? `R² ${item.headline.r2_model.toFixed(2)}`
      : "";
  return `${[h, r2, fit].filter(Boolean).join(" · ")} (${digest})`;
}

function money(value: number | boolean | null | undefined): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  const sign = value < 0 ? "−" : value > 0 ? "+" : "";
  return `${sign}$${Math.abs(Math.round(value)).toLocaleString()}`;
}

function metric(
  value: number | boolean | null | undefined,
  digits = 3,
): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return value.toFixed(digits);
}

function yearSpan(years: number[]): string {
  if (!years.length) return "—";
  return years.length === 1
    ? String(years[0])
    : `${years[0]}–${years[years.length - 1]}`;
}

export function StudySheet({
  product,
  studies,
  loading,
  error,
  settings,
  bracketTrace,
  volTrace,
  tradeNote,
  hiddenByCondition,
  onChange,
  onStepTrade,
  onClose,
}: {
  product: string;
  studies: PanelStudy[];
  loading: boolean;
  error?: string;
  settings: StudySettings;
  bracketTrace: BracketTrace | null;
  volTrace: VolatilityTrace | null;
  tradeNote?: string;
  hiddenByCondition?: boolean;
  onChange(patch: Partial<StudySettings>): void;
  onStepTrade(by: 1 | -1): void;
  onClose(): void;
}) {
  const brackets = studies.filter((s) => s.study === "bracket");
  const vols = studies.filter((s) => s.study === "volatility");
  const chosenBracket = brackets.find((s) => s.id === settings.bracket) ?? null;
  const chosenVol = vols.find((s) => s.id === settings.volatility) ?? null;
  const ledgerTrades = bracketTrace?.equity?.trades ?? 0;

  return (
    <Sheet title="Rules and models" wide onClose={onClose}>
      <p className="hint">
        Draw out-of-sample test decisions with scorable outcomes, forecasts and
        the one-position ledger from a stored study run built on this {product}{" "}
        panel. Rule decisions whose future horizon crosses a contract roll or
        unknown coverage are omitted, so a missing marker does not mean the rule
        stayed silent. Exploration without fills. Runs without traces stay on
        disk as evidence; refitting adds a new traced run here.
      </p>
      {loading && <p className="hint">Loading study runs…</p>}
      {hiddenByCondition && (
        <p className="hint check-note">
          Study overlays are hidden while a Find condition is shaded. Clear the
          condition to restore them, or read outcomes from What followed.
        </p>
      )}
      {error && (
        <p className="hint error" role="alert">
          {error}
        </p>
      )}

      <h3>Bracket rule &amp; model filter</h3>
      {brackets.length ? (
        <>
          <label className="field">
            Bracket run
            <select
              aria-label="Bracket run"
              value={chosenBracket?.id ?? ""}
              onChange={(e) => onChange({ bracket: e.target.value })}
            >
              <option value="">None</option>
              {brackets.map((item) => (
                <option key={item.id} value={item.id}>
                  {formatStudyLabel(item)}
                </option>
              ))}
            </select>
          </label>
          {chosenBracket && (
            <div className="study-card">
              <div className="study-meta">
                <code>{chosenBracket.id}</code> · digest{" "}
                <code>{chosenBracket.summary_sha256.slice(0, 12)}</code> · OOS{" "}
                {yearSpan(chosenBracket.test_years)}
              </div>
              {chosenBracket.options.cost_model === "spread" && (
                <p className="hint check-note">
                  Confirmation-calibrated cost stress: forecasts are
                  walk-forward, but the spread cost threshold was calibrated on
                  2025–2026 quotes (for stress checks, not candidate selection).
                </p>
              )}
              <div className="study-stats">
                <span>
                  Policy trades:{" "}
                  <strong>
                    {Number(
                      chosenBracket.headline.policy_trades ?? 0,
                    ).toLocaleString()}
                  </strong>
                </span>
                <span>
                  Policy net:{" "}
                  <strong>
                    {metric(chosenBracket.headline.policy_net)} ±{" "}
                    {metric(chosenBracket.headline.policy_se)}
                  </strong>
                </span>
                <span>
                  Ledger (1 pos):{" "}
                  <strong>
                    {Number(
                      chosenBracket.headline.ledger_trades ?? 0,
                    ).toLocaleString()}{" "}
                    trades · {money(chosenBracket.headline.ledger_net_usd)}
                  </strong>
                </span>
                <span>
                  Max drawdown:{" "}
                  <strong>
                    {money(
                      typeof chosenBracket.headline.ledger_drawdown_usd ===
                        "number"
                        ? -Math.abs(chosenBracket.headline.ledger_drawdown_usd)
                        : null,
                    )}
                  </strong>
                </span>
              </div>
              <label className="check">
                <input
                  type="checkbox"
                  checked={settings.decisions}
                  onChange={(e) => onChange({ decisions: e.target.checked })}
                />
                <span>Rule decisions &amp; policy trades on price</span>
                <small>
                  scorable decisions at close · hollow = declined, solid =
                  traded
                </small>
              </label>
              <label className="check">
                <input
                  type="checkbox"
                  checked={settings.brackets}
                  disabled={!settings.decisions}
                  onChange={(e) => onChange({ brackets: e.target.checked })}
                />
                <span>Stop and target brackets</span>
                <small>when ≤ 160 trades in view</small>
              </label>
              <label className="check">
                <input
                  type="checkbox"
                  checked={settings.bracketForecast}
                  onChange={(e) =>
                    onChange({ bracketForecast: e.target.checked })
                  }
                />
                <span>Bracket forecast pane (vs realized)</span>
              </label>
              <label className="check">
                <input
                  type="checkbox"
                  checked={settings.equity}
                  onChange={(e) => onChange({ equity: e.target.checked })}
                />
                <span>One-position ledger equity pane</span>
              </label>
              <div className="actions">
                <button
                  type="button"
                  disabled={!ledgerTrades}
                  onClick={() => onStepTrade(-1)}
                >
                  ◀ Prev ledger trade
                </button>
                <button
                  type="button"
                  disabled={!ledgerTrades}
                  onClick={() => onStepTrade(1)}
                >
                  Next ledger trade ▶
                </button>
              </div>
              {tradeNote && <p className="hint">{tradeNote}</p>}
            </div>
          )}
        </>
      ) : (
        !loading && (
          <p className="hint">
            No traced bracket run matches this {product} panel. Run{" "}
            <code>
              uv run research study bracket {product} --entry next_open
            </code>{" "}
            to publish one.
          </p>
        )
      )}

      <h3>Volatility model</h3>
      {vols.length ? (
        <>
          <label className="field">
            Volatility run
            <select
              aria-label="Volatility run"
              value={chosenVol?.id ?? ""}
              onChange={(e) => onChange({ volatility: e.target.value })}
            >
              <option value="">None</option>
              {vols.map((item) => (
                <option key={item.id} value={item.id}>
                  {formatStudyLabel(item)}
                </option>
              ))}
            </select>
          </label>
          {chosenVol && (
            <div className="study-card">
              <div className="study-meta">
                <code>{chosenVol.id}</code> · digest{" "}
                <code>{chosenVol.summary_sha256.slice(0, 12)}</code> · OOS{" "}
                {yearSpan(chosenVol.test_years)}
              </div>
              <div className="study-stats">
                <span>
                  Model R²: <strong>{metric(chosenVol.headline.r2_model)}</strong>
                </span>
                <span>
                  Clock R²: <strong>{metric(chosenVol.headline.r2_clock)}</strong>
                </span>
                <span>
                  Over clock:{" "}
                  <strong>
                    {metric(chosenVol.headline.r2_model_over_clock)}
                  </strong>
                </span>
              </div>
              <label className="check">
                <input
                  type="checkbox"
                  checked={settings.volForecast}
                  onChange={(e) => onChange({ volForecast: e.target.checked })}
                />
                <span>Volatility forecast pane (vs clock &amp; realized)</span>
              </label>
            </div>
          )}
        </>
      ) : (
        !loading && (
          <p className="hint">
            No traced volatility run matches this {product} panel. Run{" "}
            <code>uv run research study volatility {product}</code> to publish
            one.
          </p>
        )
      )}
    </Sheet>
  );
}
