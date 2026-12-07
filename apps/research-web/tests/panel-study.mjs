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

  const studiesLoaded = page.waitForResponse(
    (r) => r.url().includes("/api/panel/studies") && r.status() === 200,
  );
  await page.goto(`${base}/panel/#p=GC`);
  await studiesLoaded;

  // Open Study sheet via toolbar button and pick both runs.
  await page.getByRole("button", { name: /Study/ }).click();
  const sheet = page.getByRole("complementary", { name: "Rules and models" });
  await sheet.waitFor({ state: "visible", timeout: 15000 });

  const bracketLoaded = page.waitForResponse(
    (r) =>
      r.url().includes("/api/panel/trace") &&
      r.url().includes(`run=${bracketId}`) &&
      r.status() === 200,
  );
  await sheet.getByLabel("Bracket run").selectOption(bracketId);
  await bracketLoaded;

  const volLoaded = page.waitForResponse(
    (r) =>
      r.url().includes("/api/panel/trace") &&
      r.url().includes(`run=${volId}`) &&
      r.status() === 200,
  );
  await sheet.getByLabel("Volatility run").selectOption(volId);
  await volLoaded;

  // Verify the run summary cards show both IDs and the toolbar indicates active studies.
  const sheetText = await sheet.innerText();
  for (const expected of [bracketId, volId, "Policy trades:", "Model R²:"]) {
    if (!sheetText.includes(expected)) {
      failures.push(`missing ${JSON.stringify(expected)} in Study sheet`);
    }
  }

  // Step through ledger trades if the bracket run has any.
  const nextTradeBtn = sheet.getByRole("button", { name: /Next ledger trade/ });
  if (await nextTradeBtn.isEnabled()) {
    await nextTradeBtn.click();
  }

  // Verify URL hash preserves both selected runs and reloads cleanly.
  await page.waitForFunction(
    ([b, v]) =>
      location.hash.includes(`br=${b}`) && location.hash.includes(`vl=${v}`),
    [bracketId, volId],
    { timeout: 10000 },
  );
  const savedUrl = page.url();
  const reloadedBracket = page.waitForResponse(
    (r) =>
      r.url().includes("/api/panel/trace") &&
      r.url().includes(`run=${bracketId}`) &&
      r.status() === 200,
  );
  const reloadedVol = page.waitForResponse(
    (r) =>
      r.url().includes("/api/panel/trace") &&
      r.url().includes(`run=${volId}`) &&
      r.status() === 200,
  );
  await page.goto(savedUrl);
  await Promise.all([reloadedBracket, reloadedVol]);
} finally {
  await browser.close();
}
if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
