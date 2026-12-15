export type AuditStatus =
  | "active"
  | "dead_constant"
  | "low_coverage"
  | "mostly_missing";

export type ScreenHorizonEntry = {
  horizon_seconds: number;
  ic: number | null;
  t_stat: number | null;
  passed: boolean;
  agree: string | null;
  product_ic: number | null;
};

export type FeatureAuditEntry = {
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
  passed_300?: boolean | null;
  ic_900: number | null;
  t_900: number | null;
  passed_900?: boolean | null;
  ic_3600: number | null;
  t_3600: number | null;
  passed_3600?: boolean | null;
  agree_3600: string | null;
  passed: boolean | null;
  passed_horizons?: number[];
  product_ic_3600: number | null;
  screen_horizons?: Record<string, ScreenHorizonEntry>;
};

export type FeatureAuditScreenMeta = {
  path?: string;
  period?: string;
  products?: string[];
  pins?: Record<string, string>;
  horizons?: number[];
  start?: string;
  end?: string;
  sample_seconds?: number | null;
  common_rows?: boolean | null;
  min_rows?: number | null;
  resamples?: number | null;
  seed?: number | null;
  units?: string | null;
  request?: {
    features?: string[] | null;
    start?: string | null;
    end?: string | null;
    pins?: Record<string, string> | null;
    [key: string]: unknown;
  } | null;
  provenance?: {
    numpy?: string;
    uv_lock_sha?: string;
    code?: Record<string, string> | string;
    [key: string]: unknown;
  } | null;
  report_sha256?: string | null;
  pin_match?: boolean | null;
};

export type FeatureAuditResponse = {
  available: boolean;
  product: string;
  pin: string;
  pins?: Record<string, string>;
  period?: string;
  start_day?: string;
  end_day?: string;
  active_days?: number;
  sampled_rows?: number;
  sample_seconds?: number;
  redundancy_threshold?: number;
  has_screen?: boolean;
  screen?: FeatureAuditScreenMeta | null;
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

export type AuditFilter =
  | "all"
  | "active"
  | "dead_constant"
  | "low_coverage"
  | "redundant"
  | "screen_t2";

export type AuditSort =
  | "name"
  | "valid_asc"
  | "corr_desc"
  | "ic3600_desc"
  | "t3600_desc";

export function formatPct(share: number | null | undefined): string {
  if (share === null || share === undefined || !Number.isFinite(share)) {
    return "—";
  }
  return `${(share * 100).toFixed(1)}%`;
}

export function formatSigned(
  value: number | null | undefined,
  digits: number,
): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  const sign = value > 0 ? "+" : "";
  return `${sign}${value.toFixed(digits)}`;
}

export function statusMeta(status: AuditStatus | undefined): {
  label: string;
  className: string;
  title: string;
} {
  switch (status) {
    case "active":
      return {
        label: "Active",
        className: "audit-badge audit-badge-active",
        title:
          "Sufficient finite coverage (≥80%) and non-constant variation; does not imply predictive signal without a screen",
      };
    case "dead_constant":
      return {
        label: "Dead / Constant",
        className: "audit-badge audit-badge-dead",
        title: "No finite values or zero variance across sampled rows",
      };
    case "low_coverage":
      return {
        label: "Low coverage",
        className: "audit-badge audit-badge-low",
        title: "Finite coverage between 25% and 80%",
      };
    case "mostly_missing":
      return {
        label: "Mostly missing",
        className: "audit-badge audit-badge-missing",
        title: "Finite coverage below 25%",
      };
    default:
      return {
        label: "Not audited",
        className: "audit-badge audit-badge-none",
        title: "Input was not included in this audit snapshot",
      };
  }
}

export function getScreenHorizons(
  entry: FeatureAuditEntry | undefined,
): ScreenHorizonEntry[] {
  if (!entry) return [];
  const map = entry.screen_horizons;
  if (map && typeof map === "object") {
    const rows = Object.values(map).filter(
      (h) =>
        h &&
        Number.isFinite(h.horizon_seconds) &&
        (h.ic !== null || h.t_stat !== null || h.passed),
    );
    if (rows.length > 0) {
      return rows.sort((a, b) => b.horizon_seconds - a.horizon_seconds);
    }
  }
  const fallback: ScreenHorizonEntry[] = [];
  if (entry.ic_3600 !== null || entry.t_3600 !== null) {
    fallback.push({
      horizon_seconds: 3600,
      ic: entry.ic_3600,
      t_stat: entry.t_3600,
      passed: entry.passed_3600 === true,
      agree: entry.agree_3600,
      product_ic: entry.product_ic_3600,
    });
  }
  if (entry.ic_900 !== null || entry.t_900 !== null) {
    fallback.push({
      horizon_seconds: 900,
      ic: entry.ic_900,
      t_stat: entry.t_900,
      passed: entry.passed_900 === true,
      agree: null,
      product_ic: null,
    });
  }
  if (entry.ic_300 !== null || entry.t_300 !== null) {
    fallback.push({
      horizon_seconds: 300,
      ic: entry.ic_300,
      t_stat: entry.t_300,
      passed: entry.passed_300 === true,
      agree: null,
      product_ic: null,
    });
  }
  return fallback;
}

export function hasStrongScreenT(
  entry: FeatureAuditEntry | undefined,
): boolean {
  return getScreenHorizons(entry).some(
    (h) =>
      h.t_stat !== null && Number.isFinite(h.t_stat) && Math.abs(h.t_stat) >= 2,
  );
}

export function formatHorizonSummary(
  horizon: ScreenHorizonEntry,
  product: string,
  options?: { includePassTag?: boolean; tEquals?: boolean },
): string {
  const tPrefix = options?.tEquals ? "t=" : "t ";
  const parts = [`${horizon.horizon_seconds}s: ${formatSigned(horizon.ic, 4)}`];
  if (horizon.t_stat !== null && Number.isFinite(horizon.t_stat)) {
    parts.push(`(${tPrefix}${formatSigned(horizon.t_stat, 2)})`);
  }
  if (horizon.agree) {
    parts.push(`· ${horizon.agree}`);
  }
  if (horizon.product_ic !== null && Number.isFinite(horizon.product_ic)) {
    parts.push(`· ${product} ${formatSigned(horizon.product_ic, 4)}`);
  }
  if (options?.includePassTag && horizon.passed) {
    parts.push("[PASS]");
  }
  return parts.join(" ");
}

export function formatThreshold(value: number | null | undefined): string {
  const num = value ?? 0.9;
  if (!Number.isFinite(num)) return "0.90";
  const fixed2 = num.toFixed(2);
  return Number(fixed2) === num ? fixed2 : String(num);
}

export function formatScreenMetaLine(
  screen: FeatureAuditScreenMeta | null | undefined,
): string | null {
  if (!screen) return null;
  const parts: string[] = [];
  if (screen.start && screen.end) {
    parts.push(`${screen.start}..${screen.end}`);
  }
  if (screen.products && screen.products.length > 0) {
    parts.push(`[${screen.products.join(", ")}]`);
  }
  if (
    screen.sample_seconds !== null &&
    screen.sample_seconds !== undefined &&
    Number.isFinite(screen.sample_seconds)
  ) {
    parts.push(`@ ${screen.sample_seconds}s`);
  }
  if (typeof screen.common_rows === "boolean") {
    parts.push(screen.common_rows ? "common-rows" : "per-feature");
  }
  return parts.length > 0 ? parts.join(" ") : null;
}

function sortKeysDeep(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map(sortKeysDeep);
  }
  if (value !== null && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const key of Object.keys(value as Record<string, unknown>).sort()) {
      out[key] = sortKeysDeep((value as Record<string, unknown>)[key]);
    }
    return out;
  }
  return value;
}

export function buildRetireMarkdown(
  product: string,
  pin: string,
  selectedNames: string[],
  auditFeatures: Record<string, FeatureAuditEntry>,
  auditData?: FeatureAuditResponse,
): string {
  const lines = [
    `## Candidate Inputs to Retire / Prune (${product})`,
    "",
    `- Dataset pin: \`${pin}\``,
  ];
  const depPins = auditData?.pins
    ? Object.entries(auditData.pins).sort(([a], [b]) => a.localeCompare(b))
    : [];
  if (depPins.length > 1) {
    lines.push(
      `- Dependency pins: ${depPins.map(([p, v]) => `\`${p}=${v}\``).join(", ")}`,
    );
  }
  if (auditData?.start_day && auditData?.end_day) {
    const details: string[] = [
      `development \`${auditData.start_day}\`..\`${auditData.end_day}\``,
    ];
    if (auditData.active_days !== undefined) {
      details.push(`${auditData.active_days} active days`);
    }
    if (
      auditData.sampled_rows !== undefined &&
      auditData.sample_seconds !== undefined
    ) {
      details.push(
        `${auditData.sampled_rows.toLocaleString("en-US")} rows @ ${auditData.sample_seconds}s`,
      );
    }
    if (auditData.redundancy_threshold !== undefined) {
      details.push(
        `redundancy |r| >= ${formatThreshold(auditData.redundancy_threshold)}`,
      );
    }
    lines.push(`- Audit context: ${details.join(" · ")}`);
  }
  if (auditData?.screen) {
    const s = auditData.screen;
    const sParts: string[] = [];
    if (s.start && s.end) {
      sParts.push(`development \`${s.start}\`..\`${s.end}\``);
    }
    if (s.products && s.products.length > 0) {
      sParts.push(`products [${s.products.join(", ")}]`);
    }
    if (s.horizons && s.horizons.length > 0) {
      sParts.push(`horizons [${s.horizons.map((h) => `${h}s`).join(", ")}]`);
    }
    if (
      s.sample_seconds !== null &&
      s.sample_seconds !== undefined &&
      Number.isFinite(s.sample_seconds)
    ) {
      sParts.push(`sample @ ${s.sample_seconds}s`);
    }
    if (typeof s.common_rows === "boolean") {
      sParts.push(s.common_rows ? "mode: common-rows" : "mode: per-feature");
    }
    if (s.request && Array.isArray(s.request.features)) {
      sParts.push(
        `requested features (${s.request.features.length}): [${s.request.features.join(", ")}]`,
      );
    } else if (s.request && s.request.features === null) {
      sParts.push("requested features: all catalog");
    }
    if (s.min_rows !== null && s.min_rows !== undefined) {
      sParts.push(`min_rows=${s.min_rows}`);
    }
    if (s.resamples !== null && s.resamples !== undefined) {
      sParts.push(`resamples=${s.resamples}`);
    }
    if (s.seed !== null && s.seed !== undefined) {
      sParts.push(`seed=${s.seed}`);
    }
    if (s.units) {
      sParts.push(`units=${s.units}`);
    }
    if (sParts.length > 0) {
      lines.push(`- Screen provenance: ${sParts.join(" · ")}`);
    }
    const idParts: string[] = [];
    if (s.report_sha256) {
      idParts.push(`report_sha256=\`${s.report_sha256}\``);
    }
    if (s.provenance && typeof s.provenance === "object") {
      for (const [k, v] of Object.entries(s.provenance).sort(([a], [b]) =>
        a.localeCompare(b),
      )) {
        if (typeof v === "string" && v) {
          idParts.push(`${k}=\`${v}\``);
        }
      }
    }
    if (idParts.length > 0) {
      lines.push(`- Screen identity: ${idParts.join(" · ")}`);
    }
  }
  lines.push(
    `- Selected inputs (${selectedNames.length}):`,
    "",
    "| Input | Status | Valid % | Top Correlated Peer | Screen (by horizon) |",
    "| --- | --- | ---: | --- | --- |",
  );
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
    const horizons = getScreenHorizons(entry);
    const screen =
      horizons.length > 0
        ? horizons
            .map((h) =>
              formatHorizonSummary(h, product, {
                includePassTag: true,
                tEquals: true,
              }),
            )
            .join("; ")
        : "—";
    lines.push(`| \`${name}\` | ${status} | ${valid} | ${peer} | ${screen} |`);
  }
  if (auditData?.screen) {
    const s = auditData.screen;
    const screenPayload: Record<string, unknown> = {};
    if (s.report_sha256) screenPayload.report_sha256 = s.report_sha256;
    if (s.pins) screenPayload.pins = s.pins;
    if (s.request) screenPayload.request = s.request;
    if (s.provenance) screenPayload.provenance = s.provenance;
    if (Object.keys(screenPayload).length > 0) {
      lines.push(
        "",
        "<details>",
        "<summary>Screen request & calculation provenance (JSON)</summary>",
        "",
        "```json",
        JSON.stringify(sortKeysDeep(screenPayload), null, 2),
        "```",
        "</details>",
      );
    }
  }
  return lines.join("\n") + "\n";
}
