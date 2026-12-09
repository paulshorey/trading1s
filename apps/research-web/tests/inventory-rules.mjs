// Browser smoke test that a closed side rule's recorded results appear on /inventory/.
// Run by apps/backtest-runner/tests/test_panel_browser.py:
//   node tests/inventory-rules.mjs http://127.0.0.1:PORT
// Exits 77 when no Playwright browser is installed, so the caller can skip.
import { existsSync } from "node:fs";
import { chromium } from "playwright-core";

const [base] = process.argv.slice(2);
if (!existsSync(chromium.executablePath())) {
  console.error(`No browser at ${chromium.executablePath()}`);
  process.exit(77);
}
const browser = await chromium.launch({
  executablePath: chromium.executablePath(),
});
const failures = [];
try {
  const page = await browser.newPage({ viewport: { width: 980, height: 430 } });
  page.on("pageerror", (error) =>
    failures.push(`page error: ${error.message}`),
  );
  page.on("console", (message) => {
    if (message.type() === "error") failures.push(`console: ${message.text()}`);
  });
  await page.goto(`${base}/inventory/?archive=1`);
  const menu = page.getByRole("button", { name: "Menu", exact: true });
  const navigation = page.getByRole("navigation", { name: "Page navigation" });
  await menu.click();
  const panel = await navigation
    .getByRole("link", { name: "Panel explorer →" })
    .getAttribute("href");
  if (panel !== "/panel/?archive=1") {
    failures.push(`archive panel link points to ${JSON.stringify(panel)}`);
  }
  const row = page.locator("table.sides tbody tr", {
    has: page.locator("th code", { hasText: /^pivot_60$/ }),
  });
  await row.waitFor({ state: "visible", timeout: 15000 });
  const text = await row.innerText();
  for (const expected of [
    "off",
    "Failed its screen",
    "60 minutes (42): mean -0.01 (se 0.02)",
  ]) {
    if (!text.includes(expected)) {
      failures.push(
        `expected ${JSON.stringify(expected)} in row text: ${text}`,
      );
    }
  }
  if (!(await navigation.isVisible())) await menu.click();
  await navigation.getByRole("link", { name: "Rules", exact: true }).click();
  await page.waitForFunction(
    () => document.querySelector("main").scrollTop > 0,
  );
  if (await navigation.isVisible()) {
    failures.push("navigation must close after following the Rules link");
  }
} finally {
  await browser.close();
}
if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
