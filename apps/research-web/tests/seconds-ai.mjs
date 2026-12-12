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
  const compPreview = await drawerAfterReopen
    .getByLabel("Comparison Markdown preview")
    .inputValue();
  if (!compPreview.includes(revA) || !compPreview.includes("Evaluated pins:")) {
    failures.push(
      `comparison markdown missing evaluated revA pin: ${compPreview}`,
    );
  }
  await applyBtn.waitFor();

  // Fail BOTH the first Find request AND the first condition-bearing window request with 500,
  // then retry Apply with the identical condition and verify BOTH recover and match both tags.
  let failFindOnce = true;
  let failWinOnce = true;
  expectCompareError = true;
  await page.route("**/api/seconds/find*", async (route) => {
    if (failFindOnce && route.request().url().includes(revA)) {
      failFindOnce = false;
      await route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({ error: "Simulated find failure" }),
      });
      return;
    }
    await route.continue();
  });
  await page.route("**/api/seconds/window*", async (route) => {
    const u = route.request().url();
    if (failWinOnce && u.includes(revA) && u.includes("where=")) {
      failWinOnce = false;
      await route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({ error: "Simulated window failure" }),
      });
      return;
    }
    await route.continue();
  });

  await applyBtn.click();
  await page.getByLabel("Condition clauses").waitFor();
  await page.getByText(/Simulated find failure/).waitFor();
  await page.getByText(/Simulated window failure/).waitFor();
  expectCompareError = false;

  const findRetry = page.waitForResponse(
    (r) =>
      r.url().includes("/api/seconds/find") &&
      r.url().includes(revA) &&
      r.status() === 200,
  );
  const winRetry = page.waitForResponse(
    (r) =>
      r.url().includes("/api/seconds/window") &&
      r.url().includes(revA) &&
      r.url().includes("where=") &&
      r.status() === 200,
  );
  await page.getByRole("button", { name: "Apply" }).click();
  const [findResp, winResp] = await Promise.all([findRetry, winRetry]);
  const findData = await findResp.json();
  const winData = await winResp.json();
  if (!winData.blocks?.length) {
    failures.push("retried window request returned no blocks");
  }
  if ((await page.getByText(/Simulated window failure/).count()) !== 0) {
    failures.push("window error remained after identical Apply retry");
  }
  if (findData.total_stretches < 2) {
    failures.push(
      `retried Find on revA returned fewer than 2 stretches: ${JSON.stringify(findData)}`,
    );
  }
  // Verify the applied candidate actually covers BOTH tagged positive timestamps on revA
  // (and 0 on shifted revB), confirming comparison and Find used revA's actual values.
  const fullCheck = await page.evaluate(
    async ([cond, a, b]) => {
      const qA = new URLSearchParams({
        product: "GC",
        where: cond,
        pins: JSON.stringify({ GC: a }),
        limit: "10",
      });
      const qB = new URLSearchParams({
        product: "GC",
        where: cond,
        pins: JSON.stringify({ GC: b }),
        limit: "10",
      });
      const [resA, resB] = await Promise.all([
        fetch("/api/seconds/find?" + qA).then((r) => r.json()),
        fetch("/api/seconds/find?" + qB).then((r) => r.json()),
      ]);
      return { resA, resB };
    },
    [findData.condition, revA, revB],
  );
  const covers45 = fullCheck.resA.stretches?.some(
    (st) => st.start <= day1Start + 45 && day1Start + 45 <= st.end,
  );
  const covers48 = fullCheck.resA.stretches?.some(
    (st) => st.start <= day1Start + 48 && day1Start + 48 <= st.end,
  );
  if (!covers45 || !covers48 || fullCheck.resB.total_stretches !== 0) {
    failures.push(
      `candidate coverage mismatch between revA and revB: ${JSON.stringify(fullCheck)}`,
    );
  }

  // 4b. Delayed Next cancelled by Escape: late Next response must NOT restore pin,
  //     and a fresh Next afterward works cleanly.
  let delayNextOnce = true;
  let releaseNext;
  let sawDelayedNext;
  const nextSeen = new Promise((resolve) => {
    sawDelayedNext = resolve;
  });
  await page.route("**/api/seconds/find*", async (route) => {
    if (delayNextOnce && route.request().url().includes("step_only=1")) {
      delayNextOnce = false;
      sawDelayedNext();
      await new Promise((resolve) => {
        releaseNext = resolve;
      });
      await route.continue().catch(() => {});
      return;
    }
    await route.continue();
  });
  await page.getByRole("button", { name: /Next/ }).click();
  await nextSeen;
  await page.keyboard.press("Escape");
  releaseNext?.();
  await page.waitForTimeout(150);
  if ((await readout.getByRole("button", { name: /Pinned/ }).count()) !== 0) {
    failures.push("delayed Next response restored Pinned state after Escape");
  }
  await page.getByLabel("Jump to UTC timestamp").fill("2021-11-22 14:00:01");
  await page.getByLabel("Jump to UTC timestamp").press("Enter");
  await page.getByText(/Pinned 2021-11-22 14:00:01 UTC/).waitFor();
  await page.getByRole("button", { name: /Next/ }).click();
  await readout.getByText(/14:00:43/).waitFor();

  // 5. Delayed Save serialization across drawer close/reopen AND Explorer remount on case jump,
  //    plus App-owned write error persistence across remount AND list GET error + Retry recovery.
  await page.getByRole("button", { name: /Tags \(2\)/ }).click();
  const drawerForSave = page.getByRole("region", { name: "Pattern Casebook" });
  await drawerForSave.waitFor();
  let saveMode = "fail_delayed";
  let releaseSave;
  let sawSave;
  let saveSeen = new Promise((resolve) => {
    sawSave = resolve;
  });
  let failListOnce = false;
  await page.route("**/api/seconds/annotations*", async (route) => {
    const req = route.request();
    if (req.method() === "POST") {
      if (saveMode === "fail_delayed") {
        saveMode = "ok_delayed";
        sawSave();
        await new Promise((resolve) => {
          releaseSave = resolve;
        });
        await route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({ error: "Simulated delayed save failure" }),
        });
        return;
      }
      if (saveMode === "ok_delayed") {
        saveMode = "pass";
        sawSave();
        await new Promise((resolve) => {
          releaseSave = resolve;
        });
        failListOnce = true;
      }
    } else if (
      req.method() === "GET" &&
      failListOnce &&
      req.url().includes("/api/seconds/annotations?") &&
      !req.url().includes("/compare")
    ) {
      failListOnce = false;
      await route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({ error: "Simulated list reload failure" }),
      });
      return;
    }
    await route.continue();
  });

  // 5a. Delayed Save that fails AFTER remounting Explorer via a saved-case jump.
  expectCompareError = true;
  await drawerForSave.getByLabel("Pattern tag").fill("rsi_hl");
  await drawerForSave.getByLabel("Pattern note").fill("Will fail after jump");
  await drawerForSave
    .getByRole("button", { name: /Tag pinned second|Tag view end/ })
    .click();
  await saveSeen;
  await drawerForSave
    .getByRole("button", { name: /Revision A case without condition/ })
    .click();
  const jumpedAfterFail = page.getByRole("region", {
    name: "Pattern Casebook",
  });
  await jumpedAfterFail.waitFor();
  releaseSave?.();
  await jumpedAfterFail.getByText(/Simulated delayed save failure/).waitFor();
  expectCompareError = false;

  // 5b. Delayed Save across close/reopen + case jump, then failed list GET + Retry recovery.
  saveSeen = new Promise((resolve) => {
    sawSave = resolve;
  });
  await jumpedAfterFail.getByLabel("Pattern tag").fill("rsi_hl");
  await jumpedAfterFail.getByLabel("Pattern note").fill("Delayed write note");
  await jumpedAfterFail
    .getByRole("button", { name: /Tag pinned second|Tag view end/ })
    .click();
  await saveSeen;

  await jumpedAfterFail.getByRole("button", { name: "Close" }).click();
  await page.getByRole("button", { name: /Tags \(2\)/ }).click();
  const reopenedDrawer = page.getByRole("region", { name: "Pattern Casebook" });
  await reopenedDrawer.waitFor();
  if (
    !(await reopenedDrawer
      .getByRole("button", { name: `Delete annotation ${savedAId}` })
      .isDisabled())
  ) {
    failures.push(
      "Delete became enabled after closing/reopening Tags during Save",
    );
  }

  await reopenedDrawer
    .getByRole("button", { name: /Revision A case without condition/ })
    .click();
  const jumpedDrawer = page.getByRole("region", { name: "Pattern Casebook" });
  await jumpedDrawer.waitFor();
  if (
    !(await jumpedDrawer
      .getByRole("button", { name: `Delete annotation ${savedAId}` })
      .isDisabled())
  ) {
    failures.push(
      "Delete became enabled after remounting Explorer during Save",
    );
  }

  expectCompareError = true;
  releaseSave?.();
  await jumpedDrawer.getByText(/Simulated list reload failure/).waitFor();
  await page.getByRole("button", { name: "Tags (!)" }).waitFor();
  expectCompareError = false;

  await jumpedDrawer.getByRole("button", { name: "Retry" }).click();
  await page.getByRole("button", { name: /Tags \(3\)/ }).waitFor();
  await jumpedDrawer.getByText(/Delayed write note/).waitFor();
  if (
    await jumpedDrawer
      .getByRole("button", { name: `Delete annotation ${savedAId}` })
      .isDisabled()
  ) {
    failures.push("Delete stayed disabled after Save completed");
  }

  // 6. Clipboard fallback test:
  //    (a) delayed Copy for AI interrupted by opening Tags must NOT replace Tags with Snapshot;
  //    (b) fresh Copy for AI with rejecting clipboard opens Snapshot prefilled, and Escape clears it.
  await page.evaluate(() => {
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: () => Promise.reject(new Error("denied")) },
      configurable: true,
    });
  });
  let delayInspectOnce = true;
  let releaseInspect;
  let sawInspect;
  const inspectSeen = new Promise((resolve) => {
    sawInspect = resolve;
  });
  await page.route("**/api/seconds/inspect*", async (route) => {
    if (delayInspectOnce) {
      delayInspectOnce = false;
      sawInspect();
      await new Promise((resolve) => {
        releaseInspect = resolve;
      });
      await route.continue().catch(() => {});
      return;
    }
    await route.continue();
  });
  await jumpedDrawer.getByRole("button", { name: "Close" }).click();
  await page.getByRole("button", { name: "Copy for AI", exact: true }).click();
  await inspectSeen;
  await page.getByRole("button", { name: /Tags \(3\)/ }).click();
  await page.getByRole("region", { name: "Pattern Casebook" }).waitFor();
  releaseInspect?.();
  await page.waitForTimeout(150);
  if ((await page.getByRole("region", { name: "AI Snapshot" }).count()) !== 0) {
    failures.push("delayed Copy for AI fallback replaced open Tags drawer");
  }

  await page.getByRole("button", { name: "Copy for AI", exact: true }).click();
  const snapDrawer = page.getByRole("region", { name: "AI Snapshot" });
  await snapDrawer.waitFor();
  const previewVal = await snapDrawer
    .getByLabel("Snapshot Markdown preview")
    .inputValue();
  if (!previewVal.includes("## Trading1s Snapshot")) {
    failures.push(`clipboard fallback did not prefill snapshot: ${previewVal}`);
  }
  await page.keyboard.press("Escape");
  if ((await snapDrawer.count()) !== 0) {
    failures.push("Escape did not close Snapshot drawer");
  }
  await page.getByRole("button", { name: "Snapshot", exact: true }).click();
  await snapDrawer.waitFor();
  if (
    (await snapDrawer.getByLabel("Snapshot Markdown preview").count()) !== 0
  ) {
    failures.push(
      "reopening Snapshot after Escape still showed stale fallback preview",
    );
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
