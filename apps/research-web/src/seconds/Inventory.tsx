import { useMemo, useState, type ReactNode } from "react";
import { PageLayout } from "@/PageLayout";
import {
  sessionOpenView,
  useData,
  useLocation,
  useTimelineView,
  viewBounds,
  warmupDetail,
  type SessionWarmup,
  type Timeline,
} from "@/seconds/data";
import "@/seconds/inventory-audit.css";

type AuditStatus =
  | "active"
  | "dead_constant"
  | "low_coverage"
  | "mostly_missing";

type FeatureAuditEntry = {
  total_rows: number;
  valid_rows: number;
  valid_share: number;
  missing_share: number;
  zero_share: number | null;
  unique_sample_count: number;
  is_constant: boolean;
  mean: number | null;
  std: number | null;
  p05: number | null;
  p50: number | null;
  p95: number | null;
  status: AuditStatus;
  top_peer: string | null;
  top_corr: number | null;
  cluster_id: number | null;
  cluster_size: number;
  redundant: boolean;
  ic_300: number | null;
  t_300: number | null;
  ic_900: number | null;
  t_900: number | null;
  ic_3600: number | null;
  t_3600: number | null;
  agree_3600: string | null;
  passed: boolean | null;
  product_ic_3600: number | null;
};

type FeatureAuditResponse = {
  available: boolean;
  product: string;
  pin: string;
  start_day?: string;
  end_day?: string;
  active_days?: number;
  sampled_rows?: number;
  sample_seconds?: number;
  redundancy_threshold?: number;
  has_screen?: boolean;
  summary?: {
    total_features: number;
    active: number;
    dead_constant: number;
    low_coverage: number;
    mostly_missing: number;
    redundant: number;
    cluster_count: number;
    screen_passed: number;
  };
  features: Record<string, FeatureAuditEntry>;
};

type AuditFilter =
  | "all"
  | "active"
  | "dead_constant"
  | "low_coverage"
  | "redundant"
  | "screen_t2";

type AuditSort =
  | "name"
  | "valid_asc"
  | "corr_desc"
  | "ic3600_desc"
  | "t3600_desc";

function formatPct(share: number | null | undefined): string {
  if (share === null || share === undefined || !Number.isFinite(share)) {
    return "—";
  }
  return `${(share * 100).toFixed(1)}%`;
}

function formatSigned(
  value: number | null | undefined,
  digits: number,
): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  const sign = value > 0 ? "+" : "";
  return `${sign}${value.toFixed(digits)}`;
}

function statusMeta(status: AuditStatus | undefined): {
  label: string;
  className: string;
} {
  switch (status) {
    case "active":
      return { label: "Active", className: "audit-badge audit-badge-active" };
    case "dead_constant":
      return {
        label: "Dead / Constant",
        className: "audit-badge audit-badge-dead",
      };
    case "low_coverage":
      return {
        label: "Low coverage",
        className: "audit-badge audit-badge-low",
      };
    case "mostly_missing":
      return {
        label: "Mostly missing",
        className: "audit-badge audit-badge-missing",
      };
    default:
      return {
        label: "Not audited",
        className: "audit-badge audit-badge-none",
      };
  }
}

function hasStrongScreenT(entry: FeatureAuditEntry | undefined): boolean {
  if (!entry) return false;
  return (
    (entry.t_3600 !== null && Math.abs(entry.t_3600) >= 2) ||
    (entry.t_900 !== null && Math.abs(entry.t_900) >= 2) ||
    (entry.t_300 !== null && Math.abs(entry.t_300) >= 2)
  );
}

function buildRetireMarkdown(
  product: string,
  pin: string,
  selectedNames: string[],
  auditFeatures: Record<string, FeatureAuditEntry>,
): string {
  const lines = [
    `## Candidate Inputs to Retire / Prune (${product})`,
    "",
    `- Dataset pin: \`${pin.slice(0, 12)}\``,
    `- Selected inputs (${selectedNames.length}):`,
    "",
    "| Input | Status | Valid % | Top Correlated Peer | Screen 3600s IC (t) |",
    "| --- | --- | ---: | --- | --- |",
  ];
  for (const name of selectedNames) {
    const entry = auditFeatures[name];
    const status = entry ? statusMeta(entry.status).label : "Not audited";
    const valid = entry ? formatPct(entry.valid_share) : "—";
    const peer =
      entry?.top_peer && entry.top_corr !== null
        ? `\`${entry.top_peer}\` (${formatSigned(entry.top_corr, 3)})${
            entry.cluster_id !== null ? ` [C${entry.cluster_id}]` : ""
          }`
        : "—";
    const screen =
      entry?.ic_3600 !== null && entry?.ic_3600 !== undefined
        ? `${formatSigned(entry.ic_3600, 4)}${
            entry.t_3600 !== null ? ` (t=${formatSigned(entry.t_3600, 2)})` : ""
          }${entry.agree_3600 ? ` · ${entry.agree_3600}` : ""}`
        : "—";
    lines.push(`| \`${name}\` | ${status} | ${valid} | ${peer} | ${screen} |`);
  }
  return lines.join("\n") + "\n";
}

export function Inventory({
  timeline,
  product,
  productPicker,
  navigation,
}: {
  timeline: Timeline;
  product: string;
  productPicker: ReactNode;
  navigation: ReactNode;
}) {
  const { sessions, pins } = timeline;
  const { axis, hash, initial } = useTimelineView(sessions);
  const [view, setView] = useState(initial);
  const [filter, setFilter] = useState("");
  const [auditFilter, setAuditFilter] = useState<AuditFilter>("all");
  const [sortBy, setSortBy] = useState<AuditSort>("name");
  const [selectedRetire, setSelectedRetire] = useState<Set<string>>(
    () => new Set(),
  );
  const [copyStatus, setCopyStatus] = useState<string | null>(null);
  const [readinessDay, setReadinessDay] = useState(() => {
    const center = axis.toT((initial.u0 + initial.u1) / 2);
    return (
      sessions.find((s) =>
        s.segments.some(([a, b]) => a <= center && center <= b),
      ) ?? sessions[0]
    ).day;
  });
  const priorSessions = useData<Record<string, SessionWarmup>>(
    "seconds/warmup?" +
      new URLSearchParams({
        product,
        day: readinessDay,
        pins: JSON.stringify(pins),
      }),
  );
  const auditResp = useData<FeatureAuditResponse>(
    "seconds/audit?" +
      new URLSearchParams({
        product,
        pins: JSON.stringify(pins),
      }),
  );
  const auditData = auditResp?.data;
  const auditAvailable = Boolean(auditData?.available);
  const auditFeatures = useMemo(
    () => (auditAvailable ? (auditData?.features ?? {}) : {}),
    [auditAvailable, auditData],
  );
  const hasScreen = Boolean(
    auditAvailable &&
      (auditData?.has_screen ||
        Object.values(auditFeatures).some(
          (e) => e.ic_3600 !== null || e.ic_900 !== null || e.ic_300 !== null,
        )),
  );
  const thresholdLabel = (auditData?.redundancy_threshold ?? 0.9).toFixed(2);

  const { start, end } = viewBounds(axis, view);
  useLocation({
    product,
    start,
    end,
    selected: hash.get("c")?.split(","),
    candle: hash.get("candle") ?? undefined,
    pins,
  });

  const counts = useMemo(() => {
    const allNames = Object.keys(timeline.features);
    let active = 0;
    let dead = 0;
    let low = 0;
    let mostlyMissing = 0;
    let redundant = 0;
    let screenT2 = 0;
    for (const name of allNames) {
      const entry = auditFeatures[name];
      if (!entry) continue;
      if (entry.status === "active") active += 1;
      else if (entry.status === "dead_constant") dead += 1;
      else if (entry.status === "low_coverage") low += 1;
      else if (entry.status === "mostly_missing") mostlyMissing += 1;
      if (entry.redundant) redundant += 1;
      if (hasStrongScreenT(entry)) screenT2 += 1;
    }
    return {
      all: allNames.length,
      active,
      dead,
      lowTotal: low + mostlyMissing,
      low,
      mostlyMissing,
      redundant,
      screenT2,
    };
  }, [timeline.features, auditFeatures]);

  const items = useMemo(() => {
    const query = filter.toLowerCase();
    const filtered = Object.entries(timeline.features).filter(
      ([name, feature]) => {
        if (
          query &&
          !(name + " " + feature.description).toLowerCase().includes(query)
        ) {
          return false;
        }
        if (!auditAvailable || auditFilter === "all") return true;
        const entry = auditFeatures[name];
        if (!entry) return false;
        switch (auditFilter) {
          case "active":
            return entry.status === "active";
          case "dead_constant":
            return entry.status === "dead_constant";
          case "low_coverage":
            return (
              entry.status === "low_coverage" ||
              entry.status === "mostly_missing"
            );
          case "redundant":
            return entry.redundant;
          case "screen_t2":
            return hasStrongScreenT(entry);
          default:
            return true;
        }
      },
    );

    if (!auditAvailable || sortBy === "name") {
      return filtered.sort(([a], [b]) => a.localeCompare(b));
    }

    const metricAsc = (val: number | null | undefined) =>
      val === null || val === undefined || !Number.isFinite(val)
        ? Number.POSITIVE_INFINITY
        : val;
    const metricAbsDesc = (val: number | null | undefined) =>
      val === null || val === undefined || !Number.isFinite(val)
        ? Number.NEGATIVE_INFINITY
        : Math.abs(val);

    return filtered.sort(([a], [b]) => {
      const ea = auditFeatures[a];
      const eb = auditFeatures[b];
      let diff = 0;
      if (sortBy === "valid_asc") {
        diff = metricAsc(ea?.valid_share) - metricAsc(eb?.valid_share);
      } else if (sortBy === "corr_desc") {
        diff = metricAbsDesc(eb?.top_corr) - metricAbsDesc(ea?.top_corr);
      } else if (sortBy === "ic3600_desc") {
        diff = metricAbsDesc(eb?.ic_3600) - metricAbsDesc(ea?.ic_3600);
      } else if (sortBy === "t3600_desc") {
        diff = metricAbsDesc(eb?.t_3600) - metricAbsDesc(ea?.t_3600);
      }
      return diff !== 0 ? diff : a.localeCompare(b);
    });
  }, [
    timeline.features,
    filter,
    auditAvailable,
    auditFilter,
    auditFeatures,
    sortBy,
  ]);

  const visibleNames = useMemo(() => items.map(([name]) => name), [items]);
  const allVisibleSelected =
    visibleNames.length > 0 &&
    visibleNames.every((name) => selectedRetire.has(name));

  function toggleRetire(name: string) {
    setCopyStatus(null);
    setSelectedRetire((prev) => {
      const next = new Set(prev);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  }

  function toggleAllVisible() {
    setCopyStatus(null);
    setSelectedRetire((prev) => {
      const next = new Set(prev);
      if (allVisibleSelected) {
        for (const name of visibleNames) next.delete(name);
      } else {
        for (const name of visibleNames) next.add(name);
      }
      return next;
    });
  }

  function selectAllDeadConstant() {
    setCopyStatus(null);
    setSelectedRetire((prev) => {
      const next = new Set(prev);
      for (const [name, entry] of Object.entries(auditFeatures)) {
        if (entry.status === "dead_constant") next.add(name);
      }
      return next;
    });
  }

  async function copyRetireList() {
    const ordered = Array.from(selectedRetire).sort((a, b) =>
      a.localeCompare(b),
    );
    if (!ordered.length) return;
    const markdown = buildRetireMarkdown(
      product,
      pins[product] ?? "",
      ordered,
      auditFeatures,
    );
    try {
      await navigator.clipboard.writeText(markdown);
      setCopyStatus(
        `Copied ${ordered.length} input${ordered.length === 1 ? "" : "s"} to clipboard`,
      );
    } catch (err) {
      setCopyStatus(`Clipboard copy failed: ${String(err)}`);
    }
  }

  const noticeError = priorSessions?.error ?? auditResp?.error;

  return (
    <PageLayout
      navigation={navigation}
      className="inventory-main"
      notice={noticeError && <p role="alert">{noticeError}</p>}
    >
      <div className="catalog">
        <h1>Training inputs</h1>
        <div className="inventory-controls">
          {productPicker}
          <label>
            History at session open{" "}
            <select
              value={readinessDay}
              onChange={(e) => {
                const session = sessions.find((s) => s.day === e.target.value);
                if (!session) return;
                setReadinessDay(session.day);
                setView(sessionOpenView(axis, session));
              }}
            >
              {sessions.map((s) => (
                <option key={s.day} value={s.day}>
                  {s.day} · {s.symbol ?? "No selected delivery"}
                </option>
              ))}
            </select>
          </label>
        </div>

        {auditData && !auditAvailable && (
          <p className="audit-hint" role="status">
            Run <code>uv run research second-audit {product}</code> to populate
            noise, redundancy, and screen diagnostics.
          </p>
        )}

        {auditAvailable && auditData && (
          <>
            <div className="audit-banner" aria-label="Input audit summary">
              <div className="audit-stats">
                <span className="audit-stat audit-stat-active">
                  <strong>{counts.active}</strong> Active
                </span>
                <span className="audit-stat audit-stat-dead">
                  <strong>{counts.dead}</strong> Dead / Constant
                </span>
                <span
                  className="audit-stat audit-stat-low"
                  title={`${counts.low} low coverage (25%–80%), ${counts.mostlyMissing} mostly missing (<25%)`}
                >
                  <strong>{counts.lowTotal}</strong> Low Coverage
                </span>
                <span className="audit-stat audit-stat-redundant">
                  <strong>{counts.redundant}</strong> Redundant (|r|≥
                  {thresholdLabel})
                </span>
              </div>
              <div className="audit-meta">
                Dev {auditData.start_day}..{auditData.end_day}
                {auditData.sampled_rows !== undefined
                  ? ` · ${auditData.sampled_rows.toLocaleString()} rows @ ${auditData.sample_seconds}s`
                  : ""}
                {hasScreen ? " · Screen merged" : ""}
              </div>
            </div>

            <div className="audit-toolbar">
              <div
                className="audit-filters"
                role="group"
                aria-label="Filter by audit status"
              >
                {(
                  [
                    ["all", `All (${counts.all})`],
                    ["active", `Active (${counts.active})`],
                    ["dead_constant", `Dead / Constant (${counts.dead})`],
                    ["low_coverage", `Low Coverage (${counts.lowTotal})`],
                    ["redundant", `Redundant (${counts.redundant})`],
                    ["screen_t2", `Screen |t|≥2 (${counts.screenT2})`],
                  ] as const
                ).map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    className="audit-filter-btn"
                    aria-pressed={auditFilter === key}
                    disabled={key === "screen_t2" && !hasScreen}
                    title={
                      key === "screen_t2" && !hasScreen
                        ? "Re-run second-audit with --screen PATH to enable screen filtering"
                        : undefined
                    }
                    onClick={() => setAuditFilter(key)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <div className="audit-controls-right">
                <label className="audit-sort-label">
                  Sort
                  <select
                    aria-label="Sort inventory"
                    value={sortBy}
                    onChange={(e) => setSortBy(e.target.value as AuditSort)}
                  >
                    <option value="name">Name</option>
                    <option value="valid_asc">Valid % asc</option>
                    <option value="corr_desc">|r| Redundancy desc</option>
                    <option value="ic3600_desc">|IC 3600s| desc</option>
                    <option value="t3600_desc">|t 3600s| desc</option>
                  </select>
                </label>
              </div>
            </div>

            <div className="audit-retire-bar">
              <button
                type="button"
                className="audit-action-btn"
                disabled={counts.dead === 0}
                onClick={selectAllDeadConstant}
              >
                Select all Dead/Constant ({counts.dead})
              </button>
              <button
                type="button"
                className="audit-action-btn audit-action-primary"
                disabled={selectedRetire.size === 0}
                onClick={copyRetireList}
              >
                Copy Retire List for AI
                {selectedRetire.size > 0 ? ` (${selectedRetire.size})` : ""}
              </button>
              {selectedRetire.size > 0 && (
                <button
                  type="button"
                  className="audit-action-btn"
                  onClick={() => {
                    setSelectedRetire(new Set());
                    setCopyStatus(null);
                  }}
                >
                  Clear selection
                </button>
              )}
              {copyStatus && (
                <span className="audit-copy-status" role="status">
                  {copyStatus}
                </span>
              )}
            </div>
          </>
        )}

        <input
          aria-label="Filter inventory"
          placeholder="Find an input"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
        <div className="catalog-table">
          <table>
            <thead>
              <tr>
                {auditAvailable && (
                  <th className="audit-check-col">
                    <input
                      type="checkbox"
                      aria-label="Select all visible inputs for retirement"
                      checked={allVisibleSelected}
                      onChange={toggleAllVisible}
                    />
                  </th>
                )}
                <th>Input</th>
                {auditAvailable && (
                  <>
                    <th>Status</th>
                    <th>Valid %</th>
                    <th>Redundant With</th>
                    <th>Screen 900s / 3600s</th>
                  </>
                )}
                <th>Definition</th>
                <th>Ready when</th>
                <th>Unit</th>
              </tr>
            </thead>
            <tbody>
              {items.map(([name, f]) => {
                const entry = auditFeatures[name];
                const badge = statusMeta(entry?.status);
                return (
                  <tr key={name}>
                    {auditAvailable && (
                      <td className="audit-check-col">
                        <input
                          type="checkbox"
                          aria-label={`Select ${name} for retirement`}
                          checked={selectedRetire.has(name)}
                          onChange={() => toggleRetire(name)}
                        />
                      </td>
                    )}
                    <td className="audit-input-cell">
                      <a
                        href={
                          "/signals/#" +
                          new URLSearchParams({
                            p: product,
                            c: name,
                            pins: JSON.stringify(timeline.pins),
                            a: String(start),
                            b: String(end),
                          })
                        }
                      >
                        {name}
                      </a>
                    </td>
                    {auditAvailable && (
                      <>
                        <td>
                          <span className={badge.className}>{badge.label}</span>
                        </td>
                        <td
                          className="audit-num"
                          title={
                            entry
                              ? `${entry.valid_rows.toLocaleString()} / ${entry.total_rows.toLocaleString()} valid` +
                                (entry.zero_share !== null
                                  ? ` · zero ${(entry.zero_share * 100).toFixed(1)}%`
                                  : "") +
                                (entry.p50 !== null
                                  ? ` · p05/p50/p95: ${entry.p05?.toPrecision(3)} / ${entry.p50.toPrecision(3)} / ${entry.p95?.toPrecision(3)}`
                                  : "")
                              : "Not included in this audit"
                          }
                        >
                          {entry ? formatPct(entry.valid_share) : "—"}
                          {entry &&
                            entry.zero_share !== null &&
                            entry.zero_share >= 0.5 && (
                              <span className="audit-sub">
                                0s: {formatPct(entry.zero_share)}
                              </span>
                            )}
                        </td>
                        <td>
                          {entry?.top_peer && entry.top_corr !== null ? (
                            <>
                              <span className="audit-peer">
                                {entry.top_peer} (
                                {formatSigned(entry.top_corr, 3)})
                              </span>
                              {entry.redundant && entry.cluster_id !== null && (
                                <span
                                  className="audit-cluster-tag"
                                  title={`Redundancy cluster ${entry.cluster_id} (${entry.cluster_size} features)`}
                                >
                                  C{entry.cluster_id} · {entry.cluster_size}
                                </span>
                              )}
                            </>
                          ) : (
                            <span className="audit-muted">—</span>
                          )}
                        </td>
                        <td className="audit-screen-cell">
                          {entry &&
                          (entry.ic_3600 !== null || entry.ic_900 !== null) ? (
                            <>
                              <div>
                                3600s: {formatSigned(entry.ic_3600, 4)}
                                {entry.t_3600 !== null
                                  ? ` (t ${formatSigned(entry.t_3600, 2)})`
                                  : ""}
                                {entry.agree_3600
                                  ? ` · ${entry.agree_3600}`
                                  : ""}
                                {entry.passed && (
                                  <span className="audit-pass-tag">PASS</span>
                                )}
                              </div>
                              {entry.ic_900 !== null && (
                                <span className="audit-sub">
                                  900s: {formatSigned(entry.ic_900, 4)}
                                  {entry.t_900 !== null
                                    ? ` (t ${formatSigned(entry.t_900, 2)})`
                                    : ""}
                                  {entry.product_ic_3600 !== null
                                    ? ` · ${product} 3600s ${formatSigned(entry.product_ic_3600, 4)}`
                                    : ""}
                                </span>
                              )}
                            </>
                          ) : (
                            <span className="audit-muted">—</span>
                          )}
                        </td>
                      </>
                    )}
                    <td>{f.description}</td>
                    <td>
                      {f.readiness}
                      {warmupDetail(priorSessions?.data?.[name])}
                      {priorSessions?.data?.[name]?.history_from && (
                        <div>
                          For a fresh build, include history from{" "}
                          {priorSessions.data[name].history_from}.
                        </div>
                      )}
                    </td>
                    <td>{f.unit}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    </PageLayout>
  );
}
