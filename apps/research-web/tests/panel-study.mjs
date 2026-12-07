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
    await nextTradeBtn.click();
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
  await findAgain.getByRole("button", { name: "Clear" }).click();

  // 4. Digest mismatch between list and trace triggers a fresh /api/panel/studies fetch
  //    and recovers cleanly with the matching digest.
  let injectedMismatch = false;
  await page.route("**/api/panel/trace*", async (route) => {
    const url = route.request().url();
    if (!injectedMismatch && url.includes(`run=${bracketId}`)) {
      injectedMismatch = true;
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
    await route.continue().catch(() => {});
  });
  const studiesRefreshed = page.waitForResponse(
    (r) => r.url().includes("/api/panel/studies") && r.status() === 200,
  );
  const traceRecovered = page.waitForResponse(
    (r) =>
      r.url().includes("/api/panel/trace") &&
      r.url().includes(`run=${bracketId}`) &&
      r.status() === 200 &&
      injectedMismatch,
  );
  // Pan slightly (press ArrowLeft) or reload saved URL to trigger trace fetch.
  await page.waitForFunction(
    ([b, v]) =>
      location.hash.includes(`br=${b}`) && location.hash.includes(`vl=${v}`),
    [bracketId, volId],
    { timeout: 10000 },
  );
  await page.goto(page.url());
  await Promise.all([studiesRefreshed, traceRecovered]);
  await page.unroute("**/api/panel/trace*");
} finally {
  await browser.close();
}
if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
