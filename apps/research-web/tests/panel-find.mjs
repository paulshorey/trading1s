// Browser smoke test of find-where on the panel page. Run by
// apps/backtest-runner/tests/test_panel_browser.py against a small fake panel:
//   node tests/panel-find.mjs http://127.0.0.1:PORT [screenshot.png]
// Exits 77 when no Playwright browser is installed, so the caller can skip.
import { existsSync } from "node:fs";
import { chromium } from "playwright-core";

const [base, shot] = process.argv.slice(2);
if (!existsSync(chromium.executablePath())) {
  console.error(`No browser at ${chromium.executablePath()}`);
  process.exit(77);
}
const browser = await chromium.launch();
const failures = [];
try {
  const page = await browser.newPage({
    viewport: { width: 1400, height: 900 },
  });
  page.on("pageerror", (error) =>
    failures.push(`page error: ${error.message}`),
  );
  page.on("console", (message) => {
    if (message.type() === "error") failures.push(`console: ${message.text()}`);
  });
  const shaded = page.waitForResponse(
    (r) => r.url().includes("/api/panel/window") && r.url().includes("where="),
  );
  await page.goto(`${base}/panel/`);
  await page.getByRole("button", { name: "Find where" }).click();
  const sheet = page.getByRole("complementary", { name: "Find where" });
  await sheet.getByLabel("Input of clause 1").selectOption("mom_60");
  await sheet.getByLabel("Operator of clause 1").selectOption("<");
  await sheet.getByLabel("Value of clause 1").fill("0");
  await sheet.getByRole("button", { name: "Shade" }).click();
  const window = await (await shaded).json();
  if (!window.match?.some((v) => v > 0))
    failures.push("the window came back without matched buckets");
  if (window.condition !== "mom_60 < 0")
    failures.push(`window condition ${window.condition}`);
  const hash = new URLSearchParams(new URL(page.url()).hash.slice(1));
  if (hash.get("w") !== "mom_60 < 0")
    failures.push(`address lacks the condition: ${page.url()}`);

  // Step to the first stretch from the start of the timeline.
  await page.keyboard.press("Escape");
  await page.keyboard.press("a");
  await page.getByRole("button", { name: "Next stretch" }).click();
  await page
    .getByRole("status")
    .getByText(/held 10 min/)
    .waitFor({ timeout: 10000 });

  await page.keyboard.press("w");
  await sheet.getByRole("button", { name: "Show 2010–2018" }).click();
  const card = sheet.getByRole("region", { name: "What followed" });
  await card
    .getByText("What followed · 2010 to 2018")
    .waitFor({ timeout: 20000 });
  await card.getByText(/Look 1 in the log/).waitFor();

  await sheet.getByRole("button", { name: "Check 2019–2022…" }).click();
  await sheet.getByText(/development comparison/).waitFor();
  await sheet.getByRole("button", { name: "Read 2019–2022" }).click();
  await card.getByText(/2019 to 2022/).waitFor({ timeout: 20000 });
  await card.getByText(/2 looks, 1 check\./).waitFor();
  if (shot) await page.screenshot({ path: shot });
} catch (error) {
  failures.push(String(error));
} finally {
  await browser.close();
}
if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
console.log("find-where browser check passed");
