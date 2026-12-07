// Browser smoke test for Dashboard Step 4: rules, forecasts and ledger equity on /panel/.
// Run by apps/backtest-runner/tests/test_panel_browser.py:
//   node tests/panel-study.mjs http://127.0.0.1:PORT <bracket_run_id> <vol_run_id>
// Exits 77 when no Playwright browser is installed, so the caller can skip.
import { existsSync } from "node:fs";
import { chromium } from "playwright-core";

const [base, bracketId, volId] = process.argv.slice(2);
if (!existsSync(chromium.executablePath())) {
  console.error(`No browser at ${chromium.executablePath()}`);
  process.exit(77);
}
const browser = await chromium.launch({
  executablePath: chromium.executablePath(),
});
const failures = [];
try {
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  page.on("pageerror", (error) => failures.push(`page error: ${error.message}`));
  page.on("console", (message) => {
    if (message.type() === "error") failures.push(`console: ${message.text()}`);
  });

  // 1. Opening a shared URL with BOTH a Find condition and study IDs must withhold
  //    study trace requests while the condition is active.
  let traceDuringWhere = 0;
  page.on("request", (req) => {
    if (req.url().includes("/api/panel/trace")) traceDuringWhere++;
  });
  const shadedOpen = page.waitForResponse(
    (r) =>
      r.url().includes("/api/panel/window") &&
      r.url().includes("where=") &&
      r.status() === 200,
  );
  const studiesOpen = page.waitForResponse(
    (r) => r.url().includes("/api/panel/studies") && r.status() === 200,
  );
  await page.goto(
    `${base}/panel/#p=GC&c=mom_60&w=mom_60+%3C+0&br=${bracketId}&vl=${volId}`,
  );
  await Promise.all([shadedOpen, studiesOpen]);
  await page.getByText("study traces hidden while shading").waitFor({
    timeout: 10000,
  });
  if (traceDuringWhere !== 0) {
    failures.push(
      `expected 0 trace requests while URL condition was active, got ${traceDuringWhere}`,
    );
  }

  // Clear the Find condition: both selected studies must automatically load their traces.
  const bracketRestored = page.waitForResponse(
    (r) =>
      r.url().includes("/api/panel/trace") &&
      r.url().includes(`run=${bracketId}`) &&
      r.url().includes("digest=") &&
      r.status() === 200,
  );
  const volRestored = page.waitForResponse(
    (r) =>
      r.url().includes("/api/panel/trace") &&
      r.url().includes(`run=${volId}`) &&
      r.url().includes("digest=") &&
      r.status() === 200,
  );
  await page.getByRole("button", { name: /Where/ }).click();
  const findSheet = page.getByRole("complementary", { name: "Find where" });
  await findSheet.getByRole("button", { name: "Clear" }).click();
  await Promise.all([bracketRestored, volRestored]);

  // 2. Open Study sheet, verify metadata, digest, and ledger trade stepping.
  await page.getByRole("button", { name: /Study/ }).click();
  const sheet = page.getByRole("complementary", { name: "Rules and models" });
  await sheet.waitFor({ state: "visible", timeout: 15000 });
  const sheetText = await sheet.innerText();
  for (const expected of [
    bracketId,
    volId,
    "Policy trades:",
    "Model R²:",
    "scorable outcomes",
  ]) {
    if (!sheetText.includes(expected)) {
      failures.push(`missing ${JSON.stringify(expected)} in Study sheet`);
    }
  }
  const nextTradeBtn = sheet.getByRole("button", { name: /Next ledger trade/ });
  if (await nextTradeBtn.isEnabled()) {
    const settledWindow = page.waitForResponse(
      (r) => r.url().includes("/api/panel/window") && r.status() === 200,
    );
    await nextTradeBtn.click();
    await settledWindow;
    // Wait briefly for the post-animation trace fetch to finish before step 3.
    await page.waitForTimeout(250);
  }

  // 3. Applying a Find condition while a study is active must hide study traces again.
  await page.getByRole("button", { name: "Find where" }).click();
  const findAgain = page.getByRole("complementary", { name: "Find where" });
  await findAgain.getByLabel("Input of clause 1").selectOption("mom_60");
  await findAgain.getByLabel("Operator of clause 1").selectOption("<");
  await findAgain.getByLabel("Value of clause 1").fill("0");
  await findAgain.getByRole("button", { name: "Shade" }).click();
  await page.getByText("study traces hidden while shading").waitFor({
    timeout: 10000,
  });
  // 4. Digest mismatch between list and trace triggers a fresh /api/panel/studies fetch
  //    and recovers with a non-stale trace carrying the selected digest (even when the
  //    refreshed list returns the same digest as before, i.e., A -> B -> A).
  const restoredAfterClear = page.waitForResponse(
    (r) =>
      r.url().includes("/api/panel/trace") &&
      r.url().includes(`run=${bracketId}`) &&
      r.status() === 200,
  );
  await findAgain.getByRole("button", { name: "Clear" }).click();
  await restoredAfterClear;

  const events = [];
  let injectedMismatch = false;
  let resolveRecovered;
  const recovered = new Promise((resolve) => (resolveRecovered = resolve));
  await page.route("**/api/panel/studies*", async (route) => {
    const response = await route.fetch();
    if (injectedMismatch) events.push("studies_refresh");
    await route.fulfill({ response }).catch(() => {});
  });
  await page.route("**/api/panel/trace*", async (route) => {
    const url = route.request().url();
    if (!injectedMismatch && url.includes(`run=${bracketId}`)) {
      injectedMismatch = true;
      events.push("stale_trace");
      const response = await route.fetch();
      const body = await response.json();
      await route
        .fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            product: body.product,
            run: bracketId,
            revision: body.revision,
            stale: true,
            digest_changed: true,
            summary_sha256: "f".repeat(64),
          }),
        })
        .catch(() => {});
      return;
    }
    const response = await route.fetch();
    const body = await response.json();
    if (
      injectedMismatch &&
      url.includes(`run=${bracketId}`) &&
      !body.stale &&
      url.includes(`digest=${body.summary_sha256}`)
    ) {
      events.push("recovered_trace");
      resolveRecovered(body);
    }
    await route.fulfill({ response, body: JSON.stringify(body) }).catch(() => {});
  });
  // Trigger a fresh trace fetch by switching bracket to None and back to bracketId.
  await page.getByRole("button", { name: /Study/ }).click();
  const studyAgain = page.getByRole("complementary", { name: "Rules and models" });
  await studyAgain.getByLabel("Bracket run").selectOption("");
  await studyAgain.getByLabel("Bracket run").selectOption(bracketId);
  const recoveredBody = await Promise.race([
    recovered,
    new Promise((_, reject) =>
      setTimeout(() => reject(new Error(`digest recovery timed out: ${events}`)), 15000),
    ),
  ]);
  if (
    events.slice(0, 3).join(",") !==
    "stale_trace,studies_refresh,recovered_trace"
  ) {
    failures.push(`unexpected digest recovery order: ${events.join(",")}`);
  }
  if (!recoveredBody?.equity) {
    failures.push("recovered trace missing equity payload");
  }
  await page.waitForTimeout(100);
  if (await studyAgain.getByRole("alert").count()) {
    failures.push("Study sheet kept an error alert after successful digest recovery");
  }
  await page.unroute("**/api/panel/trace*");
  await page.unroute("**/api/panel/studies*");

  // 5. Padded success (`decisions: null`) followed by repeated visible-range digest
  //    mismatches with a healthy sibling volatility run must stop retrying (bounded count)
  //    and display the bracket error alert without being cleared by volatility.
  let paddedSpan = 0;
  let visibleMismatches = 0;
  await page.route("**/api/panel/trace*", async (route) => {
    const url = new URL(route.request().url());
    if (url.searchParams.get("run") === bracketId) {
      const span =
        Number(url.searchParams.get("end")) -
        Number(url.searchParams.get("start"));
      if (!paddedSpan) paddedSpan = span;
      const response = await route.fetch();
      const body = await response.json();
      if (span >= paddedSpan) {
        await route
          .fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({ ...body, decisions: null }),
          })
          .catch(() => {});
        return;
      }
      visibleMismatches++;
      await route
        .fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            product: body.product,
            run: bracketId,
            revision: body.revision,
            stale: true,
            digest_changed: true,
            summary_sha256: "e".repeat(64),
          }),
        })
        .catch(() => {});
      return;
    }
    await route.continue().catch(() => {});
  });
  await studyAgain.getByLabel("Bracket run").selectOption("");
  await studyAgain.getByLabel("Bracket run").selectOption(bracketId);
  await studyAgain
    .getByRole("alert")
    .filter({ hasText: "Bracket run changed repeatedly" })
    .waitFor({ timeout: 10000 });
  if (visibleMismatches !== 3) {
    failures.push(`expected 3 visible-range mismatch attempts (initial + 2 retries), got ${visibleMismatches}`);
  }
  await page.unroute("**/api/panel/trace*");

  // 6. Chart-layer assertion for next_open gaps: both accepted and declined decision
  //    triangles must sit at `(d.t, decision_price)` with fill encoding `take`, while
  //    trade paths, stop/target boxes, and entry diamonds anchor at `(entry_t, entry_price)`.
  const layerCheck = await page.evaluate(async () => {
    const { studyDecisionLayers, STUDY_DEFAULTS } = await import(
      "/src/panel/content.ts"
    );
    const trace = {
      product: "GC",
      panel: "p",
      revision: "r",
      run: "bracket-test",
      study: "bracket",
      study_id: "id",
      summary_sha256: "a".repeat(64),
      trace_version: 1,
      options: { horizon: 60, entry: "next_open", stops: "gap", cost_model: "base" },
      headline: {},
      count: 3,
      total: 3,
      decisions: {
        // 0: declined at (1000, 100.0)
        // 1: consecutive-bar accepted next_open with coincident timestamp (t === entry_t === 2000)
        //    and a price gap (decision_price 101.0 -> entry_price 101.5)
        // 2: post-closure accepted next_open with both time and price shift
        //    (t 3000, decision_price 102.0 -> entry_t 6600, entry_price 103.25)
        t: [1000, 2000, 3000],
        entry_t: [1000, 2000, 6600],
        exit_t: [1060, 2600, 7200],
        side: [1, 1, -1],
        take: [0, 1, 1],
        ledger: [0, 1, 0],
        hit: [0, 1, -1],
        forecast: [-0.1, 0.3, 0.25],
        chance: [0.3, 0.6, 0.55],
        cost: [0.05, 0.05, 0.05],
        gross: [0.0, 0.5, -0.3],
        net: [-0.05, 0.45, -0.35],
        usd: [-10, 200, -150],
        decision_price: [100.0, 101.0, 102.0],
        entry_price: [100.0, 101.5, 103.25],
        stop_price: [99.0, 100.5, 104.25],
        target_price: [102.0, 103.5, 101.25],
        exit_price: [100.0, 103.5, 104.25],
      },
      forecast_series: {
        t: [],
        forecast: [],
        cost: [],
        actual: [],
        take: [],
        count: 0,
        stride: 1,
      },
      equity: {
        t: [],
        entry_t: [],
        trade_usd: [],
        cum_usd: [],
        trades: 0,
        net_usd: 0,
        drawdown_usd: 0,
      },
    };
    const notes = [];
    const layers = studyDecisionLayers(trace, { ...STUDY_DEFAULTS }, notes, [
      900, 8000,
    ]);
    const boxes = layers.find((l) => l.type === "boxes")?.items ?? [];
    const segments = layers.find((l) => l.type === "segments")?.items ?? [];
    const markers = layers.find((l) => l.type === "markers")?.items ?? [];
    return { boxes, segments, markers };
  });
  const triangles = layerCheck.markers.filter(
    (m) => m.shape === "up" || m.shape === "down",
  );
  const diamonds = layerCheck.markers.filter((m) => m.shape === "diamond");
  if (triangles.length !== 3) {
    failures.push(`expected 3 decision triangles, got ${triangles.length}`);
  } else {
    const [dec0, dec1, dec2] = triangles;
    if (!(dec0.t === 1000 && dec0.y === 100.0 && dec0.hollow === true)) {
      failures.push(`declined triangle misplaced: ${JSON.stringify(dec0)}`);
    }
    if (!(dec1.t === 2000 && dec1.y === 101.0 && !dec1.hollow)) {
      failures.push(
        `consecutive-bar accepted triangle must sit at decision close (2000, 101.0), got ${JSON.stringify(dec1)}`,
      );
    }
    if (!(dec2.t === 3000 && dec2.y === 102.0 && !dec2.hollow)) {
      failures.push(
        `post-closure accepted triangle must sit at decision close (3000, 102.0), got ${JSON.stringify(dec2)}`,
      );
    }
  }
  if (
    layerCheck.segments.length !== 2 ||
    layerCheck.segments[0].t0 !== 2000 ||
    layerCheck.segments[0].y0 !== 101.5 ||
    layerCheck.segments[1].t0 !== 6600 ||
    layerCheck.segments[1].y0 !== 103.25
  ) {
    failures.push(
      `trade paths must anchor at modeled entries: ${JSON.stringify(layerCheck.segments)}`,
    );
  }
  if (
    layerCheck.boxes.length !== 4 ||
    layerCheck.boxes[0].t0 !== 2000 ||
    layerCheck.boxes[0].y0 !== 101.5 ||
    layerCheck.boxes[2].t0 !== 6600 ||
    layerCheck.boxes[2].y0 !== 103.25
  ) {
    failures.push(
      `stop/target boxes must anchor at modeled entries: ${JSON.stringify(layerCheck.boxes)}`,
    );
  }
  if (
    diamonds.length !== 2 ||
    !(diamonds[0].t === 2000 && diamonds[0].y === 101.5 && diamonds[0].hollow) ||
    !(diamonds[1].t === 6600 && diamonds[1].y === 103.25 && diamonds[1].hollow)
  ) {
    failures.push(
      `expected hollow entry diamonds at both price-gap and closure-gap entries, got ${JSON.stringify(diamonds)}`,
    );
  }

  // 7. Spread-cost runs must identify confirmation-calibrated cost stress in the Study sheet.
  await page.route("**/api/panel/studies*", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    const studies = (body.studies ?? []).map((s) =>
      s.id === bracketId
        ? { ...s, options: { ...s.options, cost_model: "spread" } }
        : s,
    );
    await route
      .fulfill({ response, body: JSON.stringify({ ...body, studies }) })
      .catch(() => {});
  });
  await page.goto(`${base}/panel/#p=GC&c=mom_60&br=${bracketId}`);
  await page.getByRole("button", { name: /Study/ }).click();
  const spreadSheet = page.getByRole("complementary", {
    name: "Rules and models",
  });
  await spreadSheet
    .getByText("Confirmation-calibrated cost stress:")
    .waitFor({ timeout: 10000 });
  const spreadSelectText = await spreadSheet
    .getByLabel("Bracket run")
    .innerText();
  if (!spreadSelectText.includes("spread (conf. stress)")) {
    failures.push(
      `expected spread label in Bracket run selector, got ${JSON.stringify(spreadSelectText)}`,
    );
  }
  await page.unroute("**/api/panel/studies*");
} finally {
  await browser.close();
}
if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
