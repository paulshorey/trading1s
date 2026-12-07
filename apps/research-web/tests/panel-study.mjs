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
  for (const expected of [bracketId, volId, "Policy trades:", "Model R²:"]) {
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
} finally {
  await browser.close();
}
if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
