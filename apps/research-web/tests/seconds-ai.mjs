// Browser regression test for /signals/ AI explorer tools. Run by
// apps/backtest-runner/tests/test_second_inspect.py::test_seconds_ai_explorer_in_the_browser.
// Exits 77 when no Playwright browser is installed, so the caller can skip.
import { existsSync } from "node:fs";
import { chromium } from "playwright-core";

const [base, revA, revB, savedAId, negId, day1StartRaw] = process.argv.slice(2);
const day1Start = Number(day1StartRaw);

if (!existsSync(chromium.executablePath())) {
  console.error(`No browser at ${chromium.executablePath()}`);
  process.exit(77);
}

const browser = await chromium.launch({
  executablePath: chromium.executablePath(),
});
const failures = [];
let expectCompareError = false;

try {
  const page = await browser.newPage({
    viewport: { width: 1400, height: 900 },
  });
  page.on("pageerror", (error) =>
    failures.push(`page error: ${error.message}`),
  );
  page.on("console", (message) => {
    if (expectCompareError && /status of 500/.test(message.text())) return;
    if (message.type() === "error") failures.push(`console: ${message.text()}`);
  });

  // 1. Open /signals/ at a 60s manual display step on revision B (current).
  await page.goto(
    `${base}/signals/#p=GC&a=${day1Start}&b=${day1Start + 60}&c=rsi_15,rsi_low_class_15&s=60`,
  );
  await page.getByRole("button", { name: /Tags \(3\)/ }).waitFor();

  // 2. Test off-bucket pinned readout (Finding 3): Find where -> Next jumps to day1Start+41
  //    while display step is 60s. Sidebar must show exact second 14:00:41, not bucket end 14:01:00.
  await page.getByRole("button", { name: "Find where" }).click();
  await page.getByLabel("Condition clauses").fill("rsi_low_class_15 = 1");
  await page.getByRole("button", { name: "Apply" }).click();
  await page.getByText(/1 stretches/).waitFor();

  // Move anchor before the match by jumping to day1Start+1 via UTC jump first, then step Next.
  const pointPromise = page.waitForResponse(
    (r) =>
      r.url().includes("/api/seconds/point") &&
      r.url().includes(`at=${day1Start + 41}`),
  );
  await page.getByLabel("Jump to UTC timestamp").fill("2021-11-22 14:00:01");
  await page.getByLabel("Jump to UTC timestamp").press("Enter");
  await page.getByText(/Pinned 2021-11-22 14:00:01 UTC/).waitFor();
  await page.getByRole("button", { name: /Next/ }).click();
  await pointPromise;

  const readout = page.locator(".decision-readout");
  await readout.getByRole("button", { name: /Pinned/ }).waitFor();
  // On revision B (rsi_15 shifted +10), index 40 (14:00:41) is 48.0000 vs bucket end 62.0000.
  await readout.getByText("48.0000").waitFor();
  const readoutText = await readout.textContent();
  if (!readoutText?.includes("14:00:41") || !readoutText?.includes("48.0000")) {
    failures.push(
      `pinned readout did not show exact second 14:00:41 value 48.0000: ${readoutText}`,
    );
  }
  if (readoutText?.includes("62.0000")) {
    failures.push(
      `pinned readout showed 60s bucket-end value 62.0000: ${readoutText}`,
    );
  }

  // Hovering the chart canvas must NOT overwrite the pinned readout.
  const plot = page.locator(".plot canvas").first();
  const box = await plot.boundingBox();
  if (box) {
    await page.mouse.move(box.x + box.width * 0.25, box.y + box.height * 0.4);
    await page.waitForTimeout(150);
    const afterHover = await readout.textContent();
    if (!afterHover?.includes("14:00:41") || !afterHover?.includes("48.0000")) {
      failures.push(`hover overwrote pinned readout: ${afterHover}`);
    }
  }

  // 3. Test reopening a casebook item saved under revision A with no condition (Finding 2):
  //    Currently on revision B with `where = "rsi_low_class_15 = 1"`.
  await page.getByRole("button", { name: /Tags \(3\)/ }).click();
  const drawer = page.getByRole("region", { name: "Pattern Casebook" });
  await drawer.waitFor();

  const timelineRevA = page.waitForResponse(
    (r) => r.url().includes("/api/seconds/timeline") && r.url().includes(revA),
  );
  await drawer
    .getByRole("button", { name: /Revision A case without condition/ })
    .click();
  await timelineRevA;

  // After reopening the revision A case, the URL hash must pin revA (not revB) and clear `w`.
  await page.waitForFunction(
    ([a, b]) => {
      const h = new URLSearchParams(location.hash.slice(1));
      const pins = h.get("pins") || "";
      return pins.includes(a) && !pins.includes(b) && !h.has("w");
    },
    [revA, revB],
  );
  if ((await page.getByLabel("Condition clauses").count()) !== 0) {
    failures.push("reopening a case without a condition left Find where open");
  }

  // 4. Test comparison staleness & in-flight cancellation:
  //    compare -> start delayed compare -> delete only negative while compare is in flight ->
  //    verify Compare & Tag recover (not stuck disabled) -> failed retry -> successful retry.
  const drawerAfterReopen = page.getByRole("region", {
    name: "Pattern Casebook",
  });
  await drawerAfterReopen.waitFor();
  const compareBtn = drawerAfterReopen.getByRole("button", {
    name: /Compare #rsi_hl/,
  });
  const tagBtn = drawerAfterReopen.getByRole("button", {
    name: /Tag pinned second|Tag view end/,
  });
  const applyBtn = drawerAfterReopen.getByRole("button", {
    name: "Test candidate in Find where",
  });

  await compareBtn.click();
  await applyBtn.waitFor();
  await drawerAfterReopen.getByText(/#rsi_hl: 2 pos \/ 1 neg/).waitFor();

  // Hold the next comparison in flight while deleting the negative example.
  let mode = "delay";
  let releaseDelayed;
  let sawDelayed;
  const delayedSeen = new Promise((resolve) => {
    sawDelayed = resolve;
  });
  await page.route("**/api/seconds/annotations/compare*", async (route) => {
    if (mode === "delay") {
      mode = "fail";
      sawDelayed();
      await new Promise((resolve) => {
        releaseDelayed = resolve;
      });
      await route.continue().catch(() => {});
      return;
    }
    if (mode === "fail") {
      mode = "pass";
      await route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({ error: "Simulated compare failure" }),
      });
      return;
    }
    await route.continue();
  });

  await compareBtn.click();
  await delayedSeen;

  // Delete while comparison is in flight: must invalidate comparison AND re-enable buttons after delete.
  const delBtn = drawerAfterReopen.getByRole("button", {
    name: `Delete annotation ${negId}`,
  });
  await delBtn.click();
  releaseDelayed?.();
  await page.getByRole("button", { name: /Tags \(2\)/ }).waitFor();
  if ((await applyBtn.count()) !== 0) {
    failures.push(
      "stale apply button remained after deleting negative example",
    );
  }
  if ((await compareBtn.isDisabled()) || (await tagBtn.isDisabled())) {
    failures.push(
      "Compare or Tag stayed disabled after deleting during an in-flight comparison",
    );
  }

  // Next retry fails with 500: apply action must stay hidden and buttons recover.
  expectCompareError = true;
  await compareBtn.click();
  await drawerAfterReopen.getByText(/Simulated compare failure/).waitFor();
  if ((await applyBtn.count()) !== 0) {
    failures.push("apply button appeared or stayed visible after failed retry");
  }
  expectCompareError = false;

  // Final retry succeeds: refreshed comparison shows 2 pos / 0 neg evaluated on revision A pins,
  // and applying the candidate triggers Find where on revision A returning matches.
  await compareBtn.click();
  await drawerAfterReopen.getByText(/#rsi_hl: 2 pos \/ 0 neg/).waitFor();
  await drawerAfterReopen
    .getByText(/Matches 2\/2 evaluable positive/)
    .waitFor();
  await drawerAfterReopen
    .getByText(/Evaluated on current chart pins/)
    .waitFor();
  await applyBtn.waitFor();
  const findApplied = page.waitForResponse(
    (r) => r.url().includes("/api/seconds/find") && r.url().includes(revA),
  );
  await applyBtn.click();
  await page.getByLabel("Condition clauses").waitFor();
  const findData = await (await findApplied).json();
  if (!findData.total_stretches || findData.total_stretches < 1) {
    failures.push(
      `applied candidate matched 0 stretches on revision A: ${JSON.stringify(findData)}`,
    );
  }

  // 5. Delayed Save serialization test: Delete must be disabled while Save is in flight,
  //    and after Save completes, the new case appears in the list and controls re-enable.
  await page.getByRole("button", { name: /Tags \(2\)/ }).click();
  const drawerForSave = page.getByRole("region", { name: "Pattern Casebook" });
  await drawerForSave.waitFor();
  let releaseSave;
  let sawSave;
  const saveSeen = new Promise((resolve) => {
    sawSave = resolve;
  });
  await page.route("**/api/seconds/annotations", async (route) => {
    if (route.request().method() === "POST") {
      sawSave();
      await new Promise((resolve) => {
        releaseSave = resolve;
      });
    }
    await route.continue();
  });
  await drawerForSave.getByLabel("Pattern tag").fill("rsi_hl");
  await drawerForSave.getByLabel("Pattern note").fill("Delayed write note");
  await drawerForSave
    .getByRole("button", { name: /Tag pinned second|Tag view end/ })
    .click();
  await saveSeen;
  const savedDelBtn = drawerForSave.getByRole("button", {
    name: `Delete annotation ${savedAId}`,
  });
  if (!(await savedDelBtn.isDisabled())) {
    failures.push("Delete stayed enabled while Save was in flight");
  }
  releaseSave?.();
  await page.getByRole("button", { name: /Tags \(3\)/ }).waitFor();
  await drawerForSave.getByText(/Delayed write note/).waitFor();
  if (await savedDelBtn.isDisabled()) {
    failures.push("Delete stayed disabled after Save completed");
  }

  // 6. Clipboard fallback test: when clipboard.writeText rejects, Copy for AI opens
  //    the Snapshot drawer with the already-built Markdown prefilled.
  await page.evaluate(() => {
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: () => Promise.reject(new Error("denied")) },
      configurable: true,
    });
  });
  await page.getByRole("button", { name: "Copy for AI", exact: true }).click();
  const snapDrawer = page.getByRole("region", { name: "AI Snapshot" });
  await snapDrawer.waitFor();
  const previewVal = await snapDrawer
    .getByLabel("Snapshot Markdown preview")
    .inputValue();
  if (!previewVal.includes("## Trading1s Snapshot")) {
    failures.push(`clipboard fallback did not prefill snapshot: ${previewVal}`);
  }

  // Verify savedAId is still intact in the casebook.
  const listResp = await page.evaluate(async () => {
    const r = await fetch("/api/seconds/annotations?product=GC");
    return r.json();
  });
  if (!listResp.annotations.some((a) => a.id === savedAId)) {
    failures.push("savedAId missing after browser test");
  }
} finally {
  await browser.close();
}

if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
