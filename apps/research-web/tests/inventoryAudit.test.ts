import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  buildRetireMarkdown,
  formatHorizonSummary,
  getScreenHorizons,
  hasStrongScreenT,
  type FeatureAuditEntry,
  type FeatureAuditResponse,
} from "../src/seconds/inventoryAudit.ts";

function makeEntry(overrides: Partial<FeatureAuditEntry>): FeatureAuditEntry {
  return {
    total_rows: 120,
    valid_rows: 120,
    valid_share: 1,
    missing_share: 0,
    zero_share: 0,
    unique_sample_count: 100,
    is_constant: false,
    mean: 0,
    std: 1,
    p05: -1.5,
    p50: 0,
    p95: 1.5,
    status: "active",
    top_peer: null,
    top_corr: null,
    cluster_id: null,
    cluster_size: 1,
    redundant: false,
    ic_300: null,
    t_300: null,
    passed_300: null,
    ic_900: null,
    t_900: null,
    passed_900: null,
    ic_3600: null,
    t_3600: null,
    passed_3600: null,
    agree_3600: null,
    passed: null,
    passed_horizons: [],
    product_ic_3600: null,
    screen_horizons: {},
    ...overrides,
  };
}

describe("inventoryAudit per-horizon evidence & export", () => {
  it("keeps 60s pass separate from failing 3600s", () => {
    const entry = makeEntry({
      ic_3600: -0.001,
      t_3600: -0.2,
      passed_3600: false,
      passed: true,
      passed_horizons: [60],
      screen_horizons: {
        "60": {
          horizon_seconds: 60,
          ic: 0.025,
          t_stat: 5.0,
          passed: true,
          agree: "2/2",
          product_ic: 0.028,
        },
        "3600": {
          horizon_seconds: 3600,
          ic: -0.001,
          t_stat: -0.2,
          passed: false,
          agree: "1/2",
          product_ic: -0.002,
        },
      },
    });

    const horizons = getScreenHorizons(entry);
    assert.deepEqual(
      horizons.map((h) => h.horizon_seconds),
      [3600, 60],
    );
    assert.equal(horizons[0].passed, false);
    assert.equal(horizons[1].passed, true);
    assert.equal(hasStrongScreenT(entry), true);

    const md = buildRetireMarkdown("GC", "a".repeat(64), ["mom_60"], {
      mom_60: entry,
    });
    assert.match(md, /3600s: -0\.0010 \(t=-0\.20\) · 1\/2 · GC -0\.0020;/);
    assert.doesNotMatch(md, /3600s:[^;]*\[PASS\]/);
    assert.match(
      md,
      /60s: \+0\.0250 \(t=\+5\.00\) · 2\/2 · GC \+0\.0280 \[PASS\]/,
    );
  });

  it("includes strong 300s-only results in filter, display, and export", () => {
    const entry = makeEntry({
      ic_300: 0.018,
      t_300: 3.2,
      passed_300: false,
      passed: false,
      screen_horizons: {
        "300": {
          horizon_seconds: 300,
          ic: 0.018,
          t_stat: 3.2,
          passed: false,
          agree: "2/2",
          product_ic: 0.021,
        },
      },
    });

    const horizons = getScreenHorizons(entry);
    assert.equal(horizons.length, 1);
    assert.equal(horizons[0].horizon_seconds, 300);
    assert.equal(hasStrongScreenT(entry), true);
    assert.equal(
      formatHorizonSummary(horizons[0], "GC"),
      "300s: +0.0180 (t +3.20) · 2/2 · GC +0.0210",
    );
  });

  it("renders 3600s-only product IC independently of 900s and includes full audit context in export", () => {
    const gcPin = "1".repeat(64);
    const esPin = "2".repeat(64);
    const entry = makeEntry({
      ic_3600: -0.041,
      t_3600: -5.125,
      passed_3600: true,
      agree_3600: "2/2",
      product_ic_3600: -0.048,
      passed: true,
      passed_horizons: [3600],
      screen_horizons: {
        "3600": {
          horizon_seconds: 3600,
          ic: -0.041,
          t_stat: -5.125,
          passed: true,
          agree: "2/2",
          product_ic: -0.048,
        },
      },
    });
    const auditData: FeatureAuditResponse = {
      available: true,
      product: "GC",
      pin: gcPin,
      pins: { ES: esPin, GC: gcPin },
      period: "development",
      start_day: "2021-11-22",
      end_day: "2021-11-23",
      active_days: 2,
      sampled_rows: 120,
      sample_seconds: 2,
      redundancy_threshold: 0.9,
      has_screen: true,
      screen: {
        period: "development",
        products: ["GC", "ES"],
        pins: { ES: esPin, GC: gcPin },
        horizons: [3600],
        start: "2021-11-22",
        end: "2021-11-23",
      },
      features: { rsi_15: entry },
    };

    const horizons = getScreenHorizons(entry);
    assert.equal(horizons.length, 1);
    assert.equal(
      formatHorizonSummary(horizons[0], "GC"),
      "3600s: -0.0410 (t -5.13) · 2/2 · GC -0.0480",
    );

    const md = buildRetireMarkdown(
      "GC",
      gcPin,
      ["rsi_15"],
      auditData.features,
      auditData,
    );
    assert.match(md, new RegExp(`Dataset pin: \`${gcPin}\``));
    assert.match(md, new RegExp(`ES=${esPin}`));
    assert.match(md, /development `2021-11-22`\.\.`2021-11-23`/);
    assert.match(md, /Screen provenance: .*products \[GC, ES\]/);
    assert.match(
      md,
      /3600s: -0\.0410 \(t=-5\.13\) · 2\/2 · GC -0\.0480 \[PASS\]/,
    );
  });

  it("distinguishes screen sampling/mode/digest and preserves exact redundancy threshold in export", () => {
    const gcPin = "1".repeat(64);
    const esPin = "2".repeat(64);
    const entry = makeEntry({
      ic_3600: -0.041,
      t_3600: -5.125,
      passed_3600: true,
      screen_horizons: {
        "3600": {
          horizon_seconds: 3600,
          ic: -0.041,
          t_stat: -5.125,
          passed: true,
          agree: "2/2",
          product_ic: -0.048,
        },
      },
    });
    const baseAudit: FeatureAuditResponse = {
      available: true,
      product: "GC",
      pin: gcPin,
      pins: { ES: esPin, GC: gcPin },
      period: "development",
      start_day: "2021-11-22",
      end_day: "2021-11-23",
      active_days: 2,
      sampled_rows: 120,
      sample_seconds: 300,
      redundancy_threshold: 0.925,
      has_screen: true,
      features: { rsi_15: entry },
    };

    const mdPerFeature = buildRetireMarkdown(
      "GC",
      gcPin,
      ["rsi_15"],
      baseAudit.features,
      {
        ...baseAudit,
        screen: {
          period: "development",
          products: ["GC", "ES"],
          pins: { ES: esPin, GC: gcPin },
          horizons: [3600],
          start: "2021-11-22",
          end: "2021-11-23",
          sample_seconds: 60,
          common_rows: false,
          min_rows: 500,
          resamples: 200,
          seed: 11,
          units: "horizon volatility units",
          request: { features: null },
          provenance: { code: "code-sha-1" },
          report_sha256: "a".repeat(64),
        },
      },
    );

    const mdCommonRows = buildRetireMarkdown(
      "GC",
      gcPin,
      ["rsi_15"],
      baseAudit.features,
      {
        ...baseAudit,
        screen: {
          period: "development",
          products: ["GC", "ES"],
          pins: { ES: esPin, GC: gcPin },
          horizons: [3600],
          start: "2021-11-22",
          end: "2021-11-23",
          sample_seconds: 300,
          common_rows: true,
          min_rows: 1000,
          resamples: 400,
          seed: 22,
          units: "horizon volatility units",
          request: {
            features: ["rsi_15", "mom_60"],
            start: "2021-11-01",
            end: "2021-11-30",
            pins: { ES: esPin, GC: gcPin },
          },
          provenance: {
            numpy: "2.2.0",
            uv_lock_sha: "uv-lock-sha-999",
            code: {
              "second_screen.py": "sha-screen-1",
              "second_data.py": "sha-data-2",
              "second_study.py": "sha-study-3",
              "research_stats.py": "sha-stats-4",
            },
          },
          report_sha256: "b".repeat(64),
        },
      },
    );

    assert.match(mdPerFeature, /redundancy \|r\| >= 0\.925/);
    assert.match(mdPerFeature, /sample @ 60s · mode: per-feature/);
    assert.match(mdPerFeature, /requested features: all catalog/);
    assert.match(
      mdPerFeature,
      new RegExp(`report_sha256=\`${"a".repeat(64)}\``),
    );

    assert.match(mdCommonRows, /sample @ 300s · mode: common-rows/);
    assert.match(mdCommonRows, /requested features \(2\): \[rsi_15, mom_60\]/);
    assert.match(mdCommonRows, /min_rows=1000 · resamples=400 · seed=22/);
    assert.match(
      mdCommonRows,
      new RegExp(`report_sha256=\`${"b".repeat(64)}\``),
    );
    // Production-shaped nested code hashes, uv_lock_sha, explicit requested dates, and screen pins are preserved losslessly.
    const jsonMatch = mdCommonRows.match(/```json\n([\s\S]*?)\n```/);
    assert.ok(jsonMatch, "expected fenced JSON provenance block");
    assert.deepEqual(JSON.parse(jsonMatch[1]), {
      pins: { ES: esPin, GC: gcPin },
      provenance: {
        code: {
          "research_stats.py": "sha-stats-4",
          "second_data.py": "sha-data-2",
          "second_screen.py": "sha-screen-1",
          "second_study.py": "sha-study-3",
        },
        numpy: "2.2.0",
        uv_lock_sha: "uv-lock-sha-999",
      },
      report_sha256: "b".repeat(64),
      request: {
        end: "2021-11-30",
        features: ["rsi_15", "mom_60"],
        pins: { ES: esPin, GC: gcPin },
        start: "2021-11-01",
      },
    });
    assert.notEqual(mdPerFeature, mdCommonRows);
  });
});
