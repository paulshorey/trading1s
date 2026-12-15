// Browser regression test for /signals/ AI explorer tools. Run by
// apps/backtest-runner/tests/test_second_inspect.py::test_seconds_ai_explorer_in_the_browser.
// Exits 77 when no Playwright browser is installed, so the caller can skip.
import { existsSync } from "node:fs";
import { chromium } from "playwright-core";

const [base, revA, revB, savedAId, negId, day1StartRaw, replayRunId] =
  process.argv.slice(2);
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
    if (
      expectCompareError &&
      /status of (400|404|500)|net::ERR_FAILED/.test(message.text())
    )
      return;
    if (message.type() === "error") failures.push(`console: ${message.text()}`);
  });

  // 1. Open /signals/ at a 40s window [day1Start+10, day1Start+50] with 60s manual display step
  //    on revision B (current).
  await page.goto(
    `${base}/signals/#p=GC&a=${day1Start + 10}&b=${day1Start + 50}&c=rsi_15,rsi_low_class_15&s=60`,
  );
  await page.getByRole("button", { name: /Tags \(3\)/ }).waitFor();

  // 1b. Pivot overlay selector on revB (has pivots.npz sidecars for price & rsi_15):
  //     Verify actual canvas labels (HH/HL/LL), drag backward past HL's confirmation (+45) while
  //     its extreme (+35) stays on-screen, then drag forward across +45 again.
  await page.evaluate(() => {
    window.__pivotTexts = [];
    window.__pivotFrames = [];
    const origFill = CanvasRenderingContext2D.prototype.fillText;
    const origFillRect = CanvasRenderingContext2D.prototype.fillRect;
    CanvasRenderingContext2D.prototype.fillRect = function (x, y, w, h) {
      if (x === 0 && y === 0 && w >= 400 && h >= 200) {
        window.__pivotFrames.push({ at: performance.now(), texts: [] });
      }
      return origFillRect.call(this, x, y, w, h);
    };
    CanvasRenderingContext2D.prototype.fillText = function (
      text,
      x,
      y,
      ...rest
    ) {
      const s = String(text);
      window.__pivotTexts.push(s);
      const cur = window.__pivotFrames[window.__pivotFrames.length - 1];
      if (cur) cur.texts.push(s);
      return origFill.call(this, text, x, y, ...rest);
    };
  });
  const pivotSelect = page.getByLabel("Pivot overlay");
  const pricePivotResp = page.waitForResponse(
    (r) =>
      r.url().includes("/api/seconds/pivots") &&
      r.url().includes("frame=15") &&
      r.url().includes("series=price") &&
      r.status() === 200,
  );
  const rsiPivotResp = page.waitForResponse(
    (r) =>
      r.url().includes("/api/seconds/pivots") &&
      r.url().includes("frame=15") &&
      r.url().includes("series=rsi") &&
      r.status() === 200,
  );
  await pivotSelect.selectOption("15");
  const [pricePivData, rsiPivData] = await Promise.all([
    pricePivotResp.then((r) => r.json()),
    rsiPivotResp.then((r) => r.json()),
  ]);
  if (!pricePivData.available || pricePivData.pivots.length !== 2) {
    failures.push(
      `unexpected revB price pivots payload: ${JSON.stringify(pricePivData)}`,
    );
  }
  if (!rsiPivData.available || rsiPivData.pivots.length !== 2) {
    failures.push(
      `unexpected revB rsi pivots payload: ${JSON.stringify(rsiPivData)}`,
    );
  }
  await page.waitForFunction(
    () => new URLSearchParams(location.hash.slice(1)).get("pv") === "15",
  );
  await page.waitForTimeout(150);
  const initialPivotLabels = await page.evaluate(() => [
    ...window.__pivotTexts,
  ]);
  for (const lbl of ["HH", "HL", "LL", "phase-avg RSI"]) {
    if (!initialPivotLabels.includes(lbl)) {
      failures.push(
        `expected pivot label ${lbl} drawn on revB canvas, saw ${JSON.stringify(initialPivotLabels.slice(-40))}`,
      );
    }
  }
  const hasScaledPivotTick = (texts) =>
    texts.some((t) => {
      const n = Number(t);
      return Number.isFinite(n) && n >= 1820 && n <= 1835;
    });
  if (!hasScaledPivotTick(initialPivotLabels)) {
    failures.push(
      `confirmed out-of-range pivot (1825.0) did not expand Price y-axis scale (${JSON.stringify(initialPivotLabels.slice(-40))})`,
    );
  }
  // Drag right by ~25% of plot width (shifting right edge from +50 back to ~+40, BEFORE HL's
  // confirmation at +45 while its extreme at +35 stays on screen). Assert HL disappears AND
  // its 1825.0 level stops influencing y-scale BEFORE settling (while mouse is still down), then
  // drag back left across +45 and assert HL and the expanded y-scale both return.
  const pivotPlotBox = await page.locator(".plot").boundingBox();
  if (!pivotPlotBox) {
    failures.push("missing .plot bounding box for pivot drag check");
  } else {
    const startX = pivotPlotBox.x + pivotPlotBox.width * 0.45;
    const midY = pivotPlotBox.y + pivotPlotBox.height * 0.3;
    const shiftPx = Math.round((pivotPlotBox.width - 72) * 0.25);
    await page.mouse.move(startX, midY);
    await page.mouse.down();
    await page.mouse.move(startX + shiftPx, midY, { steps: 4 });
    // Wait one animation frame (< 140ms settle delay) for paint, then clear and nudge 1px while
    // still dragging so we inspect ONLY the frame with right edge < +45.
    await page.waitForTimeout(30);
    await page.evaluate(() => {
      window.__pivotTexts = [];
    });
    await page.mouse.move(startX + shiftPx + 1, midY);
    await page.waitForTimeout(30);
    const draggedBackLabels = await page.evaluate(() => [
      ...window.__pivotTexts,
    ]);
    if (draggedBackLabels.includes("HL")) {
      failures.push(
        `causal pivot cutoff failed mid-drag: HL (confirmed +45) still drawn after panning right edge before +45 (${JSON.stringify(draggedBackLabels)})`,
      );
    }
    if (hasScaledPivotTick(draggedBackLabels)) {
      failures.push(
        `unconfirmed pivot (1825.0) influenced Price y-axis scale before confirmation (${JSON.stringify(draggedBackLabels)})`,
      );
    }
    if (!draggedBackLabels.includes("HH")) {
      failures.push(
        `expected earlier confirmed HH (+25) to remain drawn mid-drag (${JSON.stringify(draggedBackLabels)})`,
      );
    }
    await page.mouse.move(startX, midY, { steps: 4 });
    await page.waitForTimeout(30);
    await page.evaluate(() => {
      window.__pivotTexts = [];
    });
    await page.mouse.move(startX - 1, midY);
    await page.waitForTimeout(30);
    const draggedForwardLabels = await page.evaluate(() => [
      ...window.__pivotTexts,
    ]);
    if (!draggedForwardLabels.includes("HL")) {
      failures.push(
        `causal pivot cutoff failed on forward drag: HL did not reappear when panning right edge back across +45 (${JSON.stringify(draggedForwardLabels)})`,
      );
    }
    if (!hasScaledPivotTick(draggedForwardLabels)) {
      failures.push(
        `confirmed pivot (1825.0) did not re-expand Price y-axis scale on forward drag (${JSON.stringify(draggedForwardLabels)})`,
      );
    }
    await page.mouse.up();
    await page.waitForTimeout(200);

    // Shift-drag animated range zoom from ~+10 to ~+40 (220ms animation): inspect intermediate
    // animation frames BEFORE settle and verify HL (confirmed +45) never paints once the animated
    // right edge crosses below +45.
    const plotW = pivotPlotBox.width - 72;
    const selStartX = pivotPlotBox.x + plotW * 0.02;
    const selEndX = pivotPlotBox.x + plotW * 0.72;
    await page.keyboard.down("Shift");
    await page.mouse.move(selStartX, midY);
    await page.mouse.down();
    await page.mouse.move(selEndX, midY, { steps: 3 });
    const animStart = await page.evaluate(() => {
      window.__pivotFrames = [];
      return performance.now();
    });
    await page.mouse.up();
    await page.keyboard.up("Shift");
    await page.waitForTimeout(320);
    const animCheck = await page.evaluate((t0) => {
      const frames = window.__pivotFrames;
      const pastCutoffIntermediate = frames.filter(
        (f) =>
          f.at - t0 < 205 &&
          f.texts.includes("14:00:35") &&
          !f.texts.includes("14:00:45"),
      );
      return {
        totalFrames: frames.length,
        intermediateCount: pastCutoffIntermediate.length,
        leakedHL: pastCutoffIntermediate.some((f) => f.texts.includes("HL")),
        keptHH: pastCutoffIntermediate.every((f) => f.texts.includes("HH")),
      };
    }, animStart);
    if (animCheck.intermediateCount < 1) {
      failures.push(
        `Shift-drag animation did not capture an intermediate frame past +45 (${JSON.stringify(animCheck)})`,
      );
    }
    if (animCheck.leakedHL) {
      failures.push(
        `Shift-drag animation leaked unconfirmed HL on an intermediate frame (${JSON.stringify(animCheck)})`,
      );
    }
    if (!animCheck.keptHH) {
      failures.push(
        `Shift-drag animation dropped earlier confirmed HH on an intermediate frame (${JSON.stringify(animCheck)})`,
      );
    }

    // Fractional right edge before HL confirmation (+45): settle view right edge at ~+44.6
    // (where display window end rounds up to +45, while causal edge floors to +44). Verify:
    //   1. Original chart hides HL.
    //   2. Saving an unpinned Tag (`Tag view end`) focuses <= +44 and reopening still hides HL.
    //   3. Reloading the current address-bar hash still hides HL.
    //   4. Reopening the Snapshot link still hides HL.
    //   5. Advancing to +45 reveals HL again.
    const fracPage = await browser.newPage({
      viewport: { width: 1400, height: 900 },
    });
    fracPage.on("pageerror", (error) =>
      failures.push(`fracPage error: ${error.message}`),
    );
    fracPage.on("console", (message) => {
      if (
        expectCompareError &&
        /status of (400|404|500)|net::ERR_FAILED/.test(message.text())
      )
        return;
      if (message.type() === "error")
        failures.push(`fracPage console: ${message.text()}`);
    });
    await fracPage.addInitScript(() => {
      window.__pivotTexts = [];
      const origFill = CanvasRenderingContext2D.prototype.fillText;
      CanvasRenderingContext2D.prototype.fillText = function (
        text,
        x,
        y,
        ...rest
      ) {
        window.__pivotTexts.push(String(text));
        return origFill.call(this, text, x, y, ...rest);
      };
    });
    try {
      const basePivotUrl = `${base}/signals/#${new URLSearchParams({
        p: "GC",
        a: String(day1Start),
        b: String(day1Start + 50),
        c: "rsi_15",
        pv: "15",
        pins: JSON.stringify({ GC: revB }),
      })}`;
      await fracPage.goto(basePivotUrl, { waitUntil: "domcontentloaded" });
      await fracPage.waitForFunction(() =>
        (window.__pivotTexts || []).includes("HL"),
      );
      const fracBox = await fracPage.locator(".plot").boundingBox();
      if (!fracBox) {
        failures.push("fracPage plot boundingBox unavailable");
      } else {
        const fPlotW = fracBox.width - 64;
        const fMidY = fracBox.y + fracBox.height * 0.25;
        const fracWinResp = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/window") &&
            r.url().includes(`end=${day1Start + 45}`) &&
            r.status() === 200,
        );
        await fracPage.keyboard.down("Shift");
        await fracPage.mouse.move(fracBox.x + 1, fMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(fracBox.x + fPlotW * (44.6 / 50), fMidY, {
          steps: 3,
        });
        await fracPage.mouse.up();
        await fracPage.keyboard.up("Shift");
        await fracWinResp;
        await fracPage.waitForTimeout(320);

        // 1) Original fractional view hides HL and persists b = day1Start + 44 (not +45).
        const fracHash = await fracPage.evaluate(() => {
          const h = new URLSearchParams(location.hash.slice(1));
          return {
            a: Number(h.get("a")),
            b: Number(h.get("b")),
            url: location.href,
          };
        });
        if (fracHash.b !== day1Start + 44) {
          failures.push(
            `fractional right edge persisted rounded-up b=${fracHash.b} instead of ${day1Start + 44}`,
          );
        }
        await fracPage.evaluate(() => {
          window.__pivotTexts = [];
        });
        await fracPage.mouse.move(fracBox.x + 20, fMidY);
        await fracPage.waitForTimeout(150);
        const fracOrigTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        if (fracOrigTexts.includes("HL")) {
          failures.push(
            `fractional right edge (~+44.6) leaked unconfirmed HL (${JSON.stringify(fracOrigTexts)})`,
          );
        }

        // R1a) Click the visible partial rightmost candle ending at +45: must NOT pin +45!
        await fracPage.mouse.click(fracBox.x + fPlotW - 2, fMidY);
        await fracPage.waitForTimeout(120);
        if (
          (await fracPage
            .locator(".decision-readout")
            .getByRole("button", { name: /Pinned/ })
            .count()) !== 0
        ) {
          failures.push(
            "clicking partially visible future candle (+45) pinned past causal cutoff (+44)",
          );
        }

        // Build Snapshot link at this fractional view BEFORE navigating away.
        await fracPage
          .getByRole("button", { name: "Snapshot", exact: true })
          .click();
        await fracPage
          .getByRole("button", { name: "Build & Copy Markdown" })
          .click();
        const fracSnapPreview = fracPage.getByLabel(
          "Snapshot Markdown preview",
        );
        await fracSnapPreview.waitFor();
        const fracSnapMd = await fracSnapPreview.inputValue();
        const fracSnapMatch = fracSnapMd.match(/\*\*Explorer URL:\*\*\s*(\S+)/);
        const fracSnapUrl = fracSnapMatch ? fracSnapMatch[1] : "";
        if (!fracSnapUrl) {
          failures.push("fractional-edge Snapshot missing Explorer URL");
        } else {
          const snapB = Number(
            new URLSearchParams(fracSnapUrl.split("#")[1] || "").get("b"),
          );
          if (snapB !== day1Start + 44) {
            failures.push(
              `fractional-edge Snapshot URL leaked b=${snapB} instead of ${day1Start + 44}`,
            );
          }
        }
        await fracPage
          .locator(".ai-drawer")
          .getByRole("button", { name: "Close" })
          .click();

        // Save an unpinned Tag (`Tag view end`) at this fractional view: at <= +44, end === +44.
        await fracPage.getByRole("button", { name: /^Tags \(/ }).click();
        await fracPage.getByLabel("Pattern tag").fill("frac_cutoff");
        await fracPage
          .getByLabel("Pattern note")
          .fill("Before HL confirmation");
        const saveFracAnnResp = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "POST" &&
            r.status() === 200,
        );
        await fracPage.getByRole("button", { name: "Tag view end" }).click();
        const fracAnn = await saveFracAnnResp.then((r) => r.json());
        if (fracAnn.end !== day1Start + 44 || fracAnn.at > day1Start + 44) {
          failures.push(
            `unpinned fractional Tag leaked future cutoff (end=${fracAnn.end}, at=${fracAnn.at}, expected <= ${day1Start + 44})`,
          );
        }

        // 2) Reopen saved Tag via Casebook jump -> HL must remain hidden.
        await fracPage.evaluate(() => {
          window.__pivotTexts = [];
        });
        await fracPage
          .locator(".ai-ann-jump", { hasText: "Before HL confirmation" })
          .click();
        await fracPage.waitForTimeout(250);
        const fracTagTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        if (fracTagTexts.includes("HL")) {
          failures.push(
            `reopening fractional-edge Tag revealed unconfirmed HL (${JSON.stringify(fracTagTexts)})`,
          );
        }
        // Clean up temporary Tag so later casebook count assertions stay exact.
        const delFracResp = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "DELETE" &&
            r.status() === 200,
        );
        await fracPage
          .locator(".ai-ann-row", { hasText: "Before HL confirmation" })
          .locator(".ai-ann-del")
          .click();
        await delFracResp;
        await fracPage
          .locator(".ai-drawer")
          .getByRole("button", { name: "Close" })
          .click();

        // 3) Reload current address-bar hash -> HL must remain hidden.
        await fracPage.goto("about:blank");
        await fracPage.goto(fracHash.url, { waitUntil: "domcontentloaded" });
        await fracPage.waitForFunction(() =>
          (window.__pivotTexts || []).includes("HH"),
        );
        await fracPage.waitForTimeout(200);
        const reloadedHashTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        if (reloadedHashTexts.includes("HL")) {
          failures.push(
            `reloading fractional-edge hash revealed unconfirmed HL (${JSON.stringify(reloadedHashTexts)})`,
          );
        }

        // 4) Reopen Snapshot link -> HL must remain hidden.
        if (fracSnapUrl) {
          await fracPage.goto("about:blank");
          await fracPage.goto(fracSnapUrl, { waitUntil: "domcontentloaded" });
          await fracPage.waitForFunction(() =>
            (window.__pivotTexts || []).includes("HH"),
          );
          await fracPage.waitForTimeout(200);
          const reopenedSnapTexts = await fracPage.evaluate(() => [
            ...window.__pivotTexts,
          ]);
          if (reopenedSnapTexts.includes("HL")) {
            failures.push(
              `reopening fractional-edge Snapshot link revealed unconfirmed HL (${JSON.stringify(reopenedSnapTexts)})`,
            );
          }
        }

        // 5) Advance to the actual confirmation second (+45) -> HL appears!
        const confirmedUrl = `${base}/signals/#${new URLSearchParams({
          p: "GC",
          a: String(day1Start),
          b: String(day1Start + 45),
          c: "rsi_15",
          pv: "15",
          pins: JSON.stringify({ GC: revB }),
        })}`;
        await fracPage.goto("about:blank");
        await fracPage.goto(confirmedUrl, { waitUntil: "domcontentloaded" });
        await fracPage.waitForFunction(() =>
          (window.__pivotTexts || []).includes("HL"),
        );

        // R1b) Pin +45 while visible, then Shift-drag back to ~+44.6: the existing pin past
        //      the causal cutoff must clear so Copy for AI / Snapshot and Tags never leak +45
        //      or fail validation.
        await fracPage.goto("about:blank");
        await fracPage.goto(
          `${base}/signals/#${new URLSearchParams({
            p: "GC",
            a: String(day1Start),
            b: String(day1Start + 50),
            at: String(day1Start + 45),
            c: "rsi_15",
            pv: "15",
            pins: JSON.stringify({ GC: revB }),
          })}`,
          { waitUntil: "domcontentloaded" },
        );
        await fracPage
          .locator(".decision-readout")
          .getByRole("button", { name: /Pinned/ })
          .waitFor();
        const pinPanWinResp = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/window") &&
            r.url().includes(`end=${day1Start + 45}`) &&
            r.status() === 200,
        );
        await fracPage.keyboard.down("Shift");
        await fracPage.mouse.move(fracBox.x + 1, fMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(fracBox.x + fPlotW * (44.6 / 50), fMidY, {
          steps: 3,
        });
        await fracPage.mouse.up();
        await fracPage.keyboard.up("Shift");
        await pinPanWinResp;
        await fracPage.waitForTimeout(320);
        if (
          (await fracPage
            .locator(".decision-readout")
            .getByRole("button", { name: /Pinned/ })
            .count()) !== 0
        ) {
          failures.push(
            "existing pin at +45 stayed active after zooming right edge before +45",
          );
        }
        const postPanHash = await fracPage.evaluate(() => {
          const h = new URLSearchParams(location.hash.slice(1));
          return { b: Number(h.get("b")), at: h.get("at") };
        });
        if (postPanHash.b !== day1Start + 44 || postPanHash.at !== null) {
          failures.push(
            `hash still exported future pin after panning back (${JSON.stringify(postPanHash)})`,
          );
        }
        const copyInspectResp = fracPage.waitForResponse(
          (r) => r.url().includes("/api/seconds/inspect") && r.status() === 200,
        );
        await fracPage
          .getByRole("button", { name: "Copy for AI", exact: true })
          .click();
        const copySnap = await copyInspectResp.then((r) => r.json());
        if (
          copySnap.meta.end !== day1Start + 44 ||
          (copySnap.point && copySnap.point.t > day1Start + 44)
        ) {
          failures.push(
            `Copy for AI exported focus beyond causal cutoff (${JSON.stringify({ end: copySnap.meta.end, pointT: copySnap.point?.t })})`,
          );
        }
        await fracPage.keyboard.press("Escape");
        await fracPage.getByRole("button", { name: /^Tags \(/ }).click();
        await fracPage.getByLabel("Pattern tag").fill("pin_pan_cutoff");
        await fracPage
          .getByLabel("Pattern note")
          .fill("Saved after panning past pin");
        const savePostPanAnn = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "POST" &&
            r.status() === 200,
        );
        await fracPage.getByRole("button", { name: "Tag view end" }).click();
        const savedPostPan = await savePostPanAnn.then((r) => r.json());
        if (
          savedPostPan.end !== day1Start + 44 ||
          savedPostPan.at > day1Start + 44
        ) {
          failures.push(
            `Tag saved after panning past pin leaked future focus (${JSON.stringify(savedPostPan)})`,
          );
        }
        const delPostPanResp = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "DELETE" &&
            r.status() === 200,
        );
        await fracPage
          .locator(".ai-ann-row", { hasText: "Saved after panning past pin" })
          .locator(".ai-ann-del")
          .click();
        await delPostPanResp;
        await fracPage
          .locator(".ai-drawer")
          .getByRole("button", { name: "Close" })
          .click();

        // R2) Short view at the beginning of the dataset (u0=-5, u1=5 -> [T, T+5]) with a
        //     1m pivot confirmed at T+8 (between T+5 and T+10): original panned view, reload,
        //     Snapshot link, and Tag link must all preserve right edge T+5 and hide HH;
        //     advancing to T+8 reveals HH.
        const startBoundaryUrl = `${base}/signals/#${new URLSearchParams({
          p: "GC",
          a: String(day1Start),
          b: String(day1Start + 10),
          c: "rsi_15",
          pv: "1",
          pins: JSON.stringify({ GC: revB }),
        })}`;
        await fracPage.goto("about:blank");
        await fracPage.goto(startBoundaryUrl, {
          waitUntil: "domcontentloaded",
        });
        await fracPage.waitForFunction(() =>
          (window.__pivotTexts || []).includes("HH"),
        );
        // Drag right by >55% of plotW so TimeChartEngine clamps against left slack (-5..5).
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.2, fMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.85, fMidY, {
          steps: 4,
        });
        await fracPage.mouse.up();
        await fracPage.waitForTimeout(320);

        const startHash = await fracPage.evaluate(() => {
          const h = new URLSearchParams(location.hash.slice(1));
          return {
            a: Number(h.get("a")),
            b: Number(h.get("b")),
            url: location.href,
          };
        });
        if (startHash.b !== day1Start + 5) {
          failures.push(
            `left-boundary short view expected b=${day1Start + 5}, got ${startHash.b}`,
          );
        }
        await fracPage.evaluate(() => {
          window.__pivotTexts = [];
        });
        await fracPage.mouse.move(fracBox.x + 25, fMidY);
        await fracPage.waitForTimeout(150);
        const startOrigTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        if (startOrigTexts.includes("HH")) {
          failures.push(
            `left-boundary short view [T, T+5] leaked T+8 HH (${JSON.stringify(startOrigTexts)})`,
          );
        }

        // Snapshot at [T, T+5].
        await fracPage
          .getByRole("button", { name: "Snapshot", exact: true })
          .click();
        await fracPage
          .getByRole("button", { name: "Build & Copy Markdown" })
          .click();
        const startSnapPreview = fracPage.getByLabel(
          "Snapshot Markdown preview",
        );
        await startSnapPreview.waitFor();
        const startSnapMd = await startSnapPreview.inputValue();
        const startSnapMatch = startSnapMd.match(
          /\*\*Explorer URL:\*\*\s*(\S+)/,
        );
        const startSnapUrl = startSnapMatch ? startSnapMatch[1] : "";
        await fracPage
          .locator(".ai-drawer")
          .getByRole("button", { name: "Close" })
          .click();

        // Tag at [T, T+5] -> reopen -> verify HH stays hidden and b stays T+5.
        await fracPage.getByRole("button", { name: /^Tags \(/ }).click();
        await fracPage.getByLabel("Pattern tag").fill("start_boundary");
        await fracPage.getByLabel("Pattern note").fill("Start boundary T+5");
        const saveStartAnn = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "POST" &&
            r.status() === 200,
        );
        await fracPage.getByRole("button", { name: "Tag view end" }).click();
        const startAnn = await saveStartAnn.then((r) => r.json());
        if (startAnn.end !== day1Start + 5) {
          failures.push(
            `left-boundary Tag saved end=${startAnn.end} instead of ${day1Start + 5}`,
          );
        }
        await fracPage.evaluate(() => {
          window.__pivotTexts = [];
        });
        await fracPage
          .locator(".ai-ann-jump", { hasText: "Start boundary T+5" })
          .click();
        await fracPage.waitForTimeout(250);
        const startTagTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        const startTagB = await fracPage.evaluate(() =>
          Number(new URLSearchParams(location.hash.slice(1)).get("b")),
        );
        if (startTagB !== day1Start + 5 || startTagTexts.includes("HH")) {
          failures.push(
            `reopening start-boundary Tag advanced cutoff or leaked HH (b=${startTagB}, texts=${JSON.stringify(startTagTexts)})`,
          );
        }
        const delStartResp = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "DELETE" &&
            r.status() === 200,
        );
        await fracPage
          .locator(".ai-ann-row", { hasText: "Start boundary T+5" })
          .locator(".ai-ann-del")
          .click();
        await delStartResp;
        await fracPage
          .locator(".ai-drawer")
          .getByRole("button", { name: "Close" })
          .click();

        // Reload current hash -> b stays T+5 and HH stays hidden.
        await fracPage.goto("about:blank");
        await fracPage.goto(startHash.url, { waitUntil: "domcontentloaded" });
        await fracPage.waitForTimeout(250);
        const reloadedStartB = await fracPage.evaluate(() =>
          Number(new URLSearchParams(location.hash.slice(1)).get("b")),
        );
        const reloadedStartTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        if (
          reloadedStartB !== day1Start + 5 ||
          reloadedStartTexts.includes("HH")
        ) {
          failures.push(
            `reloading start-boundary hash advanced cutoff or leaked HH (b=${reloadedStartB}, texts=${JSON.stringify(reloadedStartTexts)})`,
          );
        }

        // Reopen Snapshot link -> b stays T+5 and HH stays hidden.
        if (startSnapUrl) {
          await fracPage.goto("about:blank");
          await fracPage.goto(startSnapUrl, { waitUntil: "domcontentloaded" });
          await fracPage.waitForTimeout(250);
          const snapStartB = await fracPage.evaluate(() =>
            Number(new URLSearchParams(location.hash.slice(1)).get("b")),
          );
          const snapStartTexts = await fracPage.evaluate(() => [
            ...window.__pivotTexts,
          ]);
          if (snapStartB !== day1Start + 5 || snapStartTexts.includes("HH")) {
            failures.push(
              `reopening start-boundary Snapshot link advanced cutoff or leaked HH (b=${snapStartB}, texts=${JSON.stringify(snapStartTexts)})`,
            );
          }
        }

        // Advance to T+8 -> HH appears!
        await fracPage.goto("about:blank");
        await fracPage.goto(
          `${base}/signals/#${new URLSearchParams({
            p: "GC",
            a: String(day1Start),
            b: String(day1Start + 8),
            c: "rsi_15",
            pv: "1",
            pins: JSON.stringify({ GC: revB }),
          })}`,
          { waitUntil: "domcontentloaded" },
        );
        await fracPage.waitForFunction(() =>
          (window.__pivotTexts || []).includes("HH"),
        );

        // R2b) Short range ending within the first 4 seconds ([T, T+3] < minSpan/2=5) with
        //      a 1m pivot (LL) confirmed at T+4: TimeChartEngine.setView() must preserve right
        //      edge T+3 across layout settle, hash persistence, Snapshot, and Tags without
        //      clamping forward to T+5 and revealing LL; advancing to T+4 reveals LL.
        const veryShortUrl = `${base}/signals/#${new URLSearchParams({
          p: "GC",
          a: String(day1Start),
          b: String(day1Start + 3),
          c: "rsi_15",
          pv: "1",
          pins: JSON.stringify({ GC: revB }),
        })}`;
        await fracPage.goto("about:blank");
        await fracPage.goto(veryShortUrl, { waitUntil: "domcontentloaded" });
        await fracPage.waitForTimeout(250);
        const veryShortB = await fracPage.evaluate(() =>
          Number(new URLSearchParams(location.hash.slice(1)).get("b")),
        );
        const veryShortTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        if (veryShortB !== day1Start + 3 || veryShortTexts.includes("LL")) {
          failures.push(
            `short range [T, T+3] clamped forward or leaked T+4 LL (b=${veryShortB}, texts=${JSON.stringify(veryShortTexts)})`,
          );
        }

        // Wheel zoom-in at minimum span on restored [T, T+3] must NOT snap right edge forward
        // to T+5 or reveal the T+4 LL pivot.
        await fracPage.evaluate(() => {
          window.__pivotTexts = [];
        });
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.7, fMidY);
        await fracPage.mouse.wheel(0, -240);
        await fracPage.waitForTimeout(250);
        const postWheelB = await fracPage.evaluate(() =>
          Number(new URLSearchParams(location.hash.slice(1)).get("b")),
        );
        const postWheelTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        if (postWheelB !== day1Start + 3 || postWheelTexts.includes("LL")) {
          failures.push(
            `wheel zoom-in on restored [T, T+3] advanced cutoff or leaked T+4 LL (b=${postWheelB}, texts=${JSON.stringify(postWheelTexts)})`,
          );
        }

        // Backward pointer pan (drag right) and backward horizontal-wheel pan from restored
        // [-7, 3] must stay at the left boundary without snapping forward to [-5, 5] and
        // leaking the T+4 LL pivot.
        await fracPage.evaluate(() => {
          window.__pivotTexts = [];
        });
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.4, fMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.55, fMidY, {
          steps: 3,
        });
        await fracPage.mouse.up();
        await fracPage.waitForTimeout(250);
        const postBackDragB = await fracPage.evaluate(() =>
          Number(new URLSearchParams(location.hash.slice(1)).get("b")),
        );
        const postBackDragTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        if (
          postBackDragB !== day1Start + 3 ||
          postBackDragTexts.includes("LL")
        ) {
          failures.push(
            `backward pointer pan from [-7, 3] advanced cutoff or leaked T+4 LL (b=${postBackDragB}, texts=${JSON.stringify(postBackDragTexts)})`,
          );
        }
        await fracPage.evaluate(() => {
          window.__pivotTexts = [];
        });
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.5, fMidY);
        await fracPage.mouse.wheel(-120, 0);
        await fracPage.waitForTimeout(250);
        const postBackWheelB = await fracPage.evaluate(() =>
          Number(new URLSearchParams(location.hash.slice(1)).get("b")),
        );
        const postBackWheelTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        if (
          postBackWheelB !== day1Start + 3 ||
          postBackWheelTexts.includes("LL")
        ) {
          failures.push(
            `backward horizontal wheel from [-7, 3] advanced cutoff or leaked T+4 LL (b=${postBackWheelB}, texts=${JSON.stringify(postBackWheelTexts)})`,
          );
        }

        // Fractional Shift-drag selection ending before the first completed second (u ≈ 0.8,
        // inside [-7, 3] at x = (7.8 / 10) * fPlotW) must be rejected and retain [-7, 3]
        // instead of fabricating a T+1 cutoff.
        await fracPage.keyboard.down("Shift");
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.3, fMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.78, fMidY, {
          steps: 3,
        });
        await fracPage.mouse.up();
        await fracPage.keyboard.up("Shift");
        await fracPage.waitForTimeout(250);
        const postEmptySelB = await fracPage.evaluate(() =>
          Number(new URLSearchParams(location.hash.slice(1)).get("b")),
        );
        if (postEmptySelB !== day1Start + 3) {
          failures.push(
            `selection ending before first completed second (< T+1) mutated view to b=${postEmptySelB} instead of retaining ${day1Start + 3}`,
          );
        }

        // Pinch expand from restored [-7, 3] then reverse back past minimum span: must expand
        // during pinch-in and cleanly restore [-7, 3] (hiding T+4 LL again) when reversed.
        await fracPage.evaluate(() => {
          const canvases = document.querySelectorAll(".plot canvas");
          const top = canvases[canvases.length - 1];
          const rect = top.getBoundingClientRect();
          const y = rect.top + rect.height * 0.3;
          const cx = rect.left + (rect.width - 64) * 0.5;
          const fire = (type, id, x) =>
            top.dispatchEvent(
              new PointerEvent(type, {
                bubbles: true,
                pointerId: id,
                pointerType: "touch",
                clientX: x,
                clientY: y,
                button: 0,
              }),
            );
          fire("pointerdown", 101, cx - 100);
          fire("pointerdown", 102, cx + 100);
          // Pinch fingers closer together (distance 200 -> 100 => factor 2.0, expands span).
          fire("pointermove", 101, cx - 50);
          fire("pointermove", 102, cx + 50);
          // Reverse fingers wider than start (distance 100 -> 250 => factor 0.8, hits minSpan).
          window.__pivotTexts = [];
          fire("pointermove", 101, cx - 125);
          fire("pointermove", 102, cx + 125);
          fire("pointerup", 101, cx - 125);
          fire("pointerup", 102, cx + 125);
        });
        await fracPage.waitForTimeout(260);
        const postPinchB = await fracPage.evaluate(() =>
          Number(new URLSearchParams(location.hash.slice(1)).get("b")),
        );
        const postPinchTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        if (postPinchB !== day1Start + 3 || postPinchTexts.includes("LL")) {
          failures.push(
            `pinch expand-and-reverse on [-7, 3] stuck or leaked T+4 LL (b=${postPinchB}, texts=${JSON.stringify(postPinchTexts)})`,
          );
        }

        // Inward zoom from a wider left-padded view crossing below the first completed second
        // (T+1): start from [T, T+60], pan against left slack ([-30, 30]), then pinch inward
        // centered at 30% of plot width (u=-12) through factor 0.35 (u1=2.7) -> 0.30 (u1=0.6)
        // -> 0.20 (u1=-3.6). Continuing inward must clamp at T+1 and NEVER snap forward to T+9
        // and reveal T+4 LL or T+8 HH; settled hash, Snapshot, and Tag must all stay at T+1;
        // reversing the pinch back to factor 1.0 must expand again and reveal LL & HH.
        await fracPage.goto("about:blank");
        await fracPage.goto(
          `${base}/signals/#${new URLSearchParams({
            p: "GC",
            a: String(day1Start),
            b: String(day1Start + 60),
            c: "rsi_15",
            pv: "1",
            pins: JSON.stringify({ GC: revB }),
          })}`,
          { waitUntil: "domcontentloaded" },
        );
        await fracPage.waitForFunction(() =>
          (window.__pivotTexts || []).includes("HH"),
        );
        // Drag right by >55% of plot width to reach left slack [-30, 30].
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.2, fMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.85, fMidY, {
          steps: 4,
        });
        await fracPage.mouse.up();
        await fracPage.waitForTimeout(260);
        // Pinch inward centered at 30% width through factor 0.35 -> 0.30 -> 0.20, keeping
        // the pinch open long enough to inspect intermediate frames, then settle at T+1.
        await fracPage.evaluate(() => {
          const canvases = document.querySelectorAll(".plot canvas");
          const top = canvases[canvases.length - 1];
          const rect = top.getBoundingClientRect();
          const y = rect.top + rect.height * 0.3;
          const cx = rect.left + (rect.width - 64) * 0.3;
          const fire = (type, id, x) =>
            top.dispatchEvent(
              new PointerEvent(type, {
                bubbles: true,
                pointerId: id,
                pointerType: "touch",
                clientX: x,
                clientY: y,
                button: 0,
              }),
            );
          // Start distance = 120px.
          fire("pointerdown", 201, cx - 60);
          fire("pointerdown", 202, cx + 60);
          // Expand fingers to 343px -> factor 120/343 ≈ 0.35 (u1 ≈ 2.7, hides LL at +4 & HH at +8).
          fire("pointermove", 201, cx - 171.5);
          fire("pointermove", 202, cx + 171.5);
          window.__pivotTexts = [];
          // Continue inward to 400px -> factor 0.30 (u1_raw = 0.6 < 1 -> must clamp to T+1, NOT +9!).
          fire("pointermove", 201, cx - 200);
          fire("pointermove", 202, cx + 200);
          // Continue further to 600px -> factor 0.20 (u1_raw = -3.6 < 1 -> must stay at T+1!).
          fire("pointermove", 201, cx - 300);
          fire("pointermove", 202, cx + 300);
          fire("pointerup", 201, cx - 300);
          fire("pointerup", 202, cx + 300);
        });
        await fracPage.waitForTimeout(260);
        const inwardPinchB = await fracPage.evaluate(() =>
          Number(new URLSearchParams(location.hash.slice(1)).get("b")),
        );
        const inwardPinchTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        if (
          inwardPinchB !== day1Start + 1 ||
          inwardPinchTexts.includes("LL") ||
          inwardPinchTexts.includes("HH")
        ) {
          failures.push(
            `inward left-padded pinch crossing T+1 jumped forward or leaked LL/HH (b=${inwardPinchB}, texts=${JSON.stringify(inwardPinchTexts)})`,
          );
        }
        // Snapshot & Tag at clamped T+1 must both keep end === T+1.
        await fracPage
          .getByRole("button", { name: "Snapshot", exact: true })
          .click();
        await fracPage
          .getByRole("button", { name: "Build & Copy Markdown" })
          .click();
        const t1SnapMd = await fracPage
          .getByLabel("Snapshot Markdown preview")
          .inputValue();
        const t1SnapMatch = t1SnapMd.match(/\*\*Explorer URL:\*\*\s*(\S+)/);
        const t1SnapB = t1SnapMatch
          ? Number(
              new URLSearchParams(t1SnapMatch[1].split("#")[1] || "").get("b"),
            )
          : NaN;
        if (t1SnapB !== day1Start + 1) {
          failures.push(
            `inward-pinched T+1 Snapshot leaked b=${t1SnapB} instead of ${day1Start + 1}`,
          );
        }
        await fracPage
          .locator(".ai-drawer")
          .getByRole("button", { name: "Close" })
          .click();
        await fracPage.getByRole("button", { name: /^Tags \(/ }).click();
        await fracPage.getByLabel("Pattern tag").fill("inward_t1");
        await fracPage.getByLabel("Pattern note").fill("Inward pinch T+1");
        const saveT1Ann = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "POST" &&
            r.status() === 200,
        );
        await fracPage.getByRole("button", { name: "Tag view end" }).click();
        const t1Ann = await saveT1Ann.then((r) => r.json());
        if (t1Ann.end !== day1Start + 1 || t1Ann.at !== day1Start + 1) {
          failures.push(
            `inward-pinched T+1 Tag leaked cutoff (${JSON.stringify(t1Ann)})`,
          );
        }
        const delT1Resp = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "DELETE" &&
            r.status() === 200,
        );
        await fracPage
          .locator(".ai-ann-row", { hasText: "Inward pinch T+1" })
          .locator(".ai-ann-del")
          .click();
        await delT1Resp;
        await fracPage
          .locator(".ai-drawer")
          .getByRole("button", { name: "Close" })
          .click();
        // Now reverse with a pinch-out (fingers moving closer together => factor 2.5) ->
        // intentionally expands range and reveals T+4 LL & T+8 HH again!
        await fracPage.evaluate(() => {
          const canvases = document.querySelectorAll(".plot canvas");
          const top = canvases[canvases.length - 1];
          const rect = top.getBoundingClientRect();
          const y = rect.top + rect.height * 0.3;
          const cx = rect.left + (rect.width - 64) * 0.3;
          const fire = (type, id, x) =>
            top.dispatchEvent(
              new PointerEvent(type, {
                bubbles: true,
                pointerId: id,
                pointerType: "touch",
                clientX: x,
                clientY: y,
                button: 0,
              }),
            );
          window.__pivotTexts = [];
          fire("pointerdown", 211, cx - 150);
          fire("pointerdown", 212, cx + 150);
          fire("pointermove", 211, cx - 50);
          fire("pointermove", 212, cx + 50);
          fire("pointerup", 211, cx - 50);
          fire("pointerup", 212, cx + 50);
        });
        await fracPage.waitForFunction(() => {
          const ts = window.__pivotTexts || [];
          return ts.includes("LL") && ts.includes("HH");
        });

        // Return to [T, T+3] for the remaining Snapshot & Tag round-trip checks.
        await fracPage.goto("about:blank");
        await fracPage.goto(veryShortUrl, { waitUntil: "domcontentloaded" });
        await fracPage.waitForTimeout(250);

        // Snapshot at [T, T+3] -> reopen -> stays at T+3 and hides LL.
        await fracPage
          .getByRole("button", { name: "Snapshot", exact: true })
          .click();
        await fracPage
          .getByRole("button", { name: "Build & Copy Markdown" })
          .click();
        const shortSnapPreview = fracPage.getByLabel(
          "Snapshot Markdown preview",
        );
        await shortSnapPreview.waitFor();
        const shortSnapMd = await shortSnapPreview.inputValue();
        const shortSnapMatch = shortSnapMd.match(
          /\*\*Explorer URL:\*\*\s*(\S+)/,
        );
        const shortSnapUrl = shortSnapMatch ? shortSnapMatch[1] : "";
        await fracPage
          .locator(".ai-drawer")
          .getByRole("button", { name: "Close" })
          .click();
        if (!shortSnapUrl) {
          failures.push("short range [T, T+3] Snapshot missing Explorer URL");
        } else {
          const snapB3 = Number(
            new URLSearchParams(shortSnapUrl.split("#")[1] || "").get("b"),
          );
          if (snapB3 !== day1Start + 3) {
            failures.push(
              `short range [T, T+3] Snapshot leaked b=${snapB3} instead of ${day1Start + 3}`,
            );
          }
        }

        // Tag at [T, T+3] -> reopen -> stays at T+3 and hides LL.
        await fracPage.getByRole("button", { name: /^Tags \(/ }).click();
        await fracPage.getByLabel("Pattern tag").fill("short_t3");
        await fracPage.getByLabel("Pattern note").fill("Short boundary T+3");
        const saveShort3Ann = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "POST" &&
            r.status() === 200,
        );
        await fracPage.getByRole("button", { name: "Tag view end" }).click();
        const short3Ann = await saveShort3Ann.then((r) => r.json());
        if (short3Ann.end !== day1Start + 3 || short3Ann.at > day1Start + 3) {
          failures.push(
            `short range [T, T+3] Tag leaked cutoff (${JSON.stringify(short3Ann)})`,
          );
        }
        await fracPage.evaluate(() => {
          window.__pivotTexts = [];
        });
        await fracPage
          .locator(".ai-ann-jump", { hasText: "Short boundary T+3" })
          .click();
        await fracPage.waitForTimeout(250);
        const short3TagB = await fracPage.evaluate(() =>
          Number(new URLSearchParams(location.hash.slice(1)).get("b")),
        );
        const short3TagTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        if (short3TagB !== day1Start + 3 || short3TagTexts.includes("LL")) {
          failures.push(
            `reopening [T, T+3] Tag clamped forward or leaked T+4 LL (b=${short3TagB}, texts=${JSON.stringify(short3TagTexts)})`,
          );
        }
        const delShort3Resp = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "DELETE" &&
            r.status() === 200,
        );
        await fracPage
          .locator(".ai-ann-row", { hasText: "Short boundary T+3" })
          .locator(".ai-ann-del")
          .click();
        await delShort3Resp;
        await fracPage
          .locator(".ai-drawer")
          .getByRole("button", { name: "Close" })
          .click();

        if (shortSnapUrl) {
          await fracPage.goto("about:blank");
          await fracPage.goto(shortSnapUrl, { waitUntil: "domcontentloaded" });
          await fracPage.waitForTimeout(250);
          const reopenedShort3B = await fracPage.evaluate(() =>
            Number(new URLSearchParams(location.hash.slice(1)).get("b")),
          );
          const reopenedShort3Texts = await fracPage.evaluate(() => [
            ...window.__pivotTexts,
          ]);
          if (
            reopenedShort3B !== day1Start + 3 ||
            reopenedShort3Texts.includes("LL")
          ) {
            failures.push(
              `reopening [T, T+3] Snapshot clamped forward or leaked T+4 LL (b=${reopenedShort3B}, texts=${JSON.stringify(reopenedShort3Texts)})`,
            );
          }
        }

        // Advance to T+4 -> LL appears!
        await fracPage.goto("about:blank");
        await fracPage.goto(
          `${base}/signals/#${new URLSearchParams({
            p: "GC",
            a: String(day1Start),
            b: String(day1Start + 4),
            c: "rsi_15",
            pv: "1",
            pins: JSON.stringify({ GC: revB }),
          })}`,
          { waitUntil: "domcontentloaded" },
        );
        await fracPage.waitForFunction(() =>
          (window.__pivotTexts || []).includes("LL"),
        );

        // R1c) Short Shift-drag selection (< minSpan=10s) ending before HL confirmation (+45):
        //      from [0, 50], select [+38, +43] (5s span). Engine must anchor expansion to the
        //      selected right edge (+43 -> [+33, +43]) instead of expanding right to +48,
        //      keeping HL (confirmed +45, level 1825.0) hidden and Price unscaled until the
        //      user deliberately pans forward across +45.
        await fracPage.goto("about:blank");
        await fracPage.goto(basePivotUrl, { waitUntil: "domcontentloaded" });
        await fracPage.waitForFunction(() =>
          (window.__pivotTexts || []).includes("HL"),
        );
        await fracPage.keyboard.down("Shift");
        await fracPage.mouse.move(fracBox.x + fPlotW * (38 / 50), fMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(fracBox.x + fPlotW * (43 / 50), fMidY, {
          steps: 3,
        });
        await fracPage.mouse.up();
        await fracPage.keyboard.up("Shift");
        await fracPage.waitForTimeout(350);
        const shortSelB = await fracPage.evaluate(() =>
          Number(new URLSearchParams(location.hash.slice(1)).get("b")),
        );
        await fracPage.evaluate(() => {
          window.__pivotTexts = [];
        });
        await fracPage.mouse.move(fracBox.x + 25, fMidY);
        await fracPage.waitForTimeout(150);
        const shortSelTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        const shortSelScaled = shortSelTexts.some((t) => {
          const n = Number(t);
          return Number.isFinite(n) && n >= 1815 && n <= 1835;
        });
        if (
          shortSelB > day1Start + 43 ||
          shortSelTexts.includes("HL") ||
          shortSelScaled
        ) {
          failures.push(
            `short Shift-drag selection [+38, +43] expanded past +43 or leaked HL/y-scale (b=${shortSelB}, scaled=${shortSelScaled}, texts=${JSON.stringify(shortSelTexts)})`,
          );
        }
        // Deliberate zoom-out anchored near the left keeps extreme (+35) on-screen while
        // advancing the right edge past +45 -> HL and Price y-scale (1825.0) both return!
        await fracPage.evaluate(() => {
          window.__pivotTexts = [];
        });
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.15, fMidY);
        await fracPage.mouse.wheel(0, 360);
        await fracPage.waitForFunction(() =>
          (window.__pivotTexts || []).includes("HL"),
        );
        const afterPanForwardTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        const afterPanScaled = afterPanForwardTexts.some((t) => {
          const n = Number(t);
          return Number.isFinite(n) && n >= 1815 && n <= 1835;
        });
        if (!afterPanScaled) {
          failures.push(
            `deliberate forward pan after short Shift-drag did not re-expand Price y-scale (${JSON.stringify(afterPanForwardTexts)})`,
          );
        }

        // R1d) Inward wheel zoom, inward pinch, and Shift-drag released over the right value-axis
        //      gutter (x > plotWidth) on [T, T+44] must clamp anchor/endpoints to plotWidth,
        //      never advance past T+44, keep HL (+45) hidden, and preserve b <= T+44 in Snapshot.
        await fracPage.goto("about:blank");
        await fracPage.goto(
          `${base}/signals/#${new URLSearchParams({
            p: "GC",
            a: String(day1Start),
            b: String(day1Start + 44),
            c: "rsi_15",
            pv: "15",
            pins: JSON.stringify({ GC: revB }),
          })}`,
          { waitUntil: "domcontentloaded" },
        );
        await fracPage.waitForFunction(() =>
          (window.__pivotTexts || []).includes("HH"),
        );
        await fracPage.evaluate(() => {
          window.__pivotTexts = [];
        });
        await fracPage.mouse.move(fracBox.x + fPlotW + 40, fMidY);
        await fracPage.mouse.wheel(0, -300);
        await fracPage.waitForTimeout(240);
        const gutterWheelB = await fracPage.evaluate(() =>
          Number(new URLSearchParams(location.hash.slice(1)).get("b")),
        );
        const gutterWheelTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        if (gutterWheelB > day1Start + 44 || gutterWheelTexts.includes("HL")) {
          failures.push(
            `inward wheel over value-axis gutter advanced cutoff or leaked HL (b=${gutterWheelB}, texts=${JSON.stringify(gutterWheelTexts)})`,
          );
        }
        await fracPage.evaluate(() => {
          const canvases = document.querySelectorAll(".plot canvas");
          const top = canvases[canvases.length - 1];
          const rect = top.getBoundingClientRect();
          const y = rect.top + rect.height * 0.3;
          const cx = rect.left + (rect.width - 64) + 40;
          const fire = (type, id, x) =>
            top.dispatchEvent(
              new PointerEvent(type, {
                bubbles: true,
                pointerId: id,
                pointerType: "touch",
                clientX: x,
                clientY: y,
                button: 0,
              }),
            );
          window.__pivotTexts = [];
          fire("pointerdown", 301, cx - 20);
          fire("pointerdown", 302, cx + 20);
          fire("pointermove", 301, cx - 60);
          fire("pointermove", 302, cx + 60);
          fire("pointerup", 301, cx - 60);
          fire("pointerup", 302, cx + 60);
        });
        await fracPage.waitForTimeout(240);
        const gutterPinchB = await fracPage.evaluate(() =>
          Number(new URLSearchParams(location.hash.slice(1)).get("b")),
        );
        const gutterPinchTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        if (gutterPinchB > day1Start + 44 || gutterPinchTexts.includes("HL")) {
          failures.push(
            `inward pinch over value-axis gutter advanced cutoff or leaked HL (b=${gutterPinchB}, texts=${JSON.stringify(gutterPinchTexts)})`,
          );
        }
        // Shift-drag released over the right value-axis gutter must stay <= T+44.
        await fracPage.evaluate(() => {
          window.__pivotTexts = [];
        });
        await fracPage.keyboard.down("Shift");
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.25, fMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(fracBox.x + fPlotW + 40, fMidY, {
          steps: 3,
        });
        await fracPage.mouse.up();
        await fracPage.keyboard.up("Shift");
        await fracPage.waitForTimeout(320);
        const gutterSelB = await fracPage.evaluate(() =>
          Number(new URLSearchParams(location.hash.slice(1)).get("b")),
        );
        const gutterSelTexts = await fracPage.evaluate(() => [
          ...window.__pivotTexts,
        ]);
        if (gutterSelB > day1Start + 44 || gutterSelTexts.includes("HL")) {
          failures.push(
            `Shift-drag released over value-axis gutter advanced cutoff or leaked HL (b=${gutterSelB}, texts=${JSON.stringify(gutterSelTexts)})`,
          );
        }
        await fracPage
          .getByRole("button", { name: "Snapshot", exact: true })
          .click();
        await fracPage
          .getByRole("button", { name: "Build & Copy Markdown" })
          .click();
        const gutterSnapMd = await fracPage
          .getByLabel("Snapshot Markdown preview")
          .inputValue();
        const gutterSnapMatch = gutterSnapMd.match(
          /\*\*Explorer URL:\*\*\s*(\S+)/,
        );
        const gutterSnapB = gutterSnapMatch
          ? Number(
              new URLSearchParams(gutterSnapMatch[1].split("#")[1] || "").get(
                "b",
              ),
            )
          : NaN;
        if (!(gutterSnapB <= day1Start + 44)) {
          failures.push(
            `post-gutter-zoom Snapshot leaked b=${gutterSnapB} (> ${day1Start + 44})`,
          );
        }
        await fracPage
          .locator(".ai-drawer")
          .getByRole("button", { name: "Close" })
          .click();

        // R2-find) Unpinned Find Next at fractional right edge ~+44.6 (where `rsi_low_class_15 = 1;
        //          rsi_15 < 45` starts its match precisely at +45) must pin +45 BOTH before and
        //          after reloading the saved URL; and across a compressed session closure at
        //          u1 ≈ 60.4 (causalEnd = day1Start+60, display end = day2Start+1), Find Next for
        //          `rsi_15 > 70` must pin day2Start+1 instead of skipping it.
        const findFracUrl = `${base}/signals/#${new URLSearchParams({
          p: "GC",
          a: String(day1Start),
          b: String(day1Start + 50),
          c: "rsi_15",
          w: "rsi_low_class_15 = 1; rsi_15 < 45",
          pins: JSON.stringify({ GC: revB }),
        })}`;
        await fracPage.goto("about:blank");
        await fracPage.goto(findFracUrl, { waitUntil: "domcontentloaded" });
        await fracPage.getByRole("button", { name: /Next ▶/ }).waitFor();
        const findFracWin = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/window") &&
            r.url().includes(`end=${day1Start + 45}`) &&
            r.status() === 200,
        );
        await fracPage.keyboard.down("Shift");
        await fracPage.mouse.move(fracBox.x + 1, fMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(fracBox.x + fPlotW * (44.6 / 50), fMidY, {
          steps: 3,
        });
        await fracPage.mouse.up();
        await fracPage.keyboard.up("Shift");
        await findFracWin;
        await fracPage.waitForTimeout(320);
        const savedFindFracUrl = await fracPage.evaluate(() => location.href);
        await fracPage.getByRole("button", { name: /Next ▶/ }).click();
        await fracPage.waitForFunction(
          (expectedAt) =>
            Number(new URLSearchParams(location.hash.slice(1)).get("at")) ===
            expectedAt,
          day1Start + 45,
        );
        // Reload the saved URL (integer end=+44) and press Next ▶ again -> same +45 match!
        await fracPage.goto("about:blank");
        await fracPage.goto(savedFindFracUrl, {
          waitUntil: "domcontentloaded",
        });
        await fracPage.getByRole("button", { name: /Next ▶/ }).waitFor();
        await fracPage.getByRole("button", { name: /Next ▶/ }).click();
        await fracPage.waitForFunction(
          (expectedAt) =>
            Number(new URLSearchParams(location.hash.slice(1)).get("at")) ===
            expectedAt,
          day1Start + 45,
        );

        // Across compressed closure: open [day1Start+10, day2Start+10] (span = 60s across the
        // closure at u=60), Shift-drag to u1 ≈ 60.4 (50.4 / 60 of plot width from u0=10),
        // where causalEnd = day1Start+60 while display end = day2Start+1. Press Next ▶ for
        // `rsi_15 > 70` (starts at day2Start+1) -> must pin day2Start+1!
        const day2Start = day1Start + 86400;
        const closureFindUrl = `${base}/signals/#${new URLSearchParams({
          p: "GC",
          a: String(day1Start + 10),
          b: String(day2Start + 10),
          c: "rsi_15",
          w: "rsi_15 > 70",
          pins: JSON.stringify({ GC: revB }),
        })}`;
        await fracPage.goto("about:blank");
        await fracPage.goto(closureFindUrl, { waitUntil: "domcontentloaded" });
        await fracPage.getByRole("button", { name: /Next ▶/ }).waitFor();
        const closureWin = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/window") &&
            r.url().includes(`end=${day1Start + 61}`) &&
            r.status() === 200,
        );
        await fracPage.keyboard.down("Shift");
        await fracPage.mouse.move(fracBox.x + 1, fMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(fracBox.x + fPlotW * (50.4 / 60), fMidY, {
          steps: 3,
        });
        await fracPage.mouse.up();
        await fracPage.keyboard.up("Shift");
        await closureWin;
        await fracPage.waitForTimeout(320);
        const closureB = await fracPage.evaluate(() =>
          Number(new URLSearchParams(location.hash.slice(1)).get("b")),
        );
        if (closureB !== day1Start + 60) {
          failures.push(
            `compressed-closure fractional edge persisted b=${closureB} instead of ${day1Start + 60}`,
          );
        }
        await fracPage.getByRole("button", { name: /Next ▶/ }).click();
        await fracPage.waitForFunction(
          (expectedAt) =>
            Number(new URLSearchParams(location.hash.slice(1)).get("at")) ===
            expectedAt,
          day2Start + 1,
        );

        // Pre-settlement actions: start at [day1Start, day1Start+50] with +45 pinned and
        // `rsi_low_class_15 = 1; rsi_15 < 45` (starts at +45), drag right to shift the live
        // right edge before +45 (~+42) WITHOUT waiting for the 140ms debounce, and immediately
        // invoke Copy for AI and Find Next. Both must use the live cutoff (<= +44, dropping
        // the now-future +45 pin) rather than stale settled state (+50 / +45).
        const preSettleUrl = `${base}/signals/#${new URLSearchParams({
          p: "GC",
          a: String(day1Start),
          b: String(day1Start + 50),
          at: String(day1Start + 45),
          c: "rsi_15",
          pv: "15",
          w: "rsi_low_class_15 = 1; rsi_15 < 45",
          pins: JSON.stringify({ GC: revB }),
        })}`;
        await fracPage.goto("about:blank");
        await fracPage.goto(preSettleUrl, { waitUntil: "domcontentloaded" });
        await fracPage
          .locator(".decision-readout")
          .getByRole("button", { name: /Pinned/ })
          .waitFor();
        // Drag right by ~16% of plot width (~8s backward -> right edge ~+42), then click
        // Copy for AI immediately (before the 140ms settle timer fires).
        const preInspectReq = fracPage.waitForRequest((req) =>
          req.url().includes("/api/seconds/inspect"),
        );
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.3, fMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.46, fMidY, {
          steps: 2,
        });
        await fracPage.mouse.up();
        await fracPage
          .getByRole("button", { name: "Copy for AI", exact: true })
          .click();
        const inspectUrl = new URL((await preInspectReq).url());
        const preInspectEnd = Number(inspectUrl.searchParams.get("end"));
        const preInspectAt = inspectUrl.searchParams.get("at");
        if (preInspectEnd >= day1Start + 45 || preInspectAt !== null) {
          failures.push(
            `pre-settlement Copy for AI used stale cutoff or future pin (end=${preInspectEnd}, at=${preInspectAt})`,
          );
        }
        await fracPage.keyboard.press("Escape");

        // Repeat with Find Next immediately after backward pan (before 140ms settle): must
        // send `after <= +44` (not stale +45 or +50) and pin +45, matching settled Find Next.
        await fracPage.goto("about:blank");
        await fracPage.goto(preSettleUrl, { waitUntil: "domcontentloaded" });
        await fracPage
          .locator(".decision-readout")
          .getByRole("button", { name: /Pinned/ })
          .waitFor();
        const preFindReq = fracPage.waitForRequest(
          (req) =>
            req.url().includes("/api/seconds/find") &&
            req.url().includes("step_only=1"),
        );
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.3, fMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.46, fMidY, {
          steps: 2,
        });
        await fracPage.mouse.up();
        await fracPage.getByRole("button", { name: /Next ▶/ }).click();
        const findUrl = new URL((await preFindReq).url());
        const preFindAfter = Number(findUrl.searchParams.get("after"));
        if (preFindAfter >= day1Start + 45) {
          failures.push(
            `pre-settlement Find Next sent stale after=${preFindAfter} (>= ${day1Start + 45})`,
          );
        }
        await fracPage.waitForFunction(
          (expectedAt) =>
            Number(new URLSearchParams(location.hash.slice(1)).get("at")) ===
            expectedAt,
          day1Start + 45,
        );

        // Forward-pan annotation focus & Session jump regressions:
        // (a) Pin +10 in [0, 30], pan forward past +10 (to ~[+20, +50]) and settle: Tags must
        //     offer `Tag view end` (not fail 400 on off-screen left pin +10) and save at === end.
        await fracPage.goto("about:blank");
        await fracPage.goto(
          `${base}/signals/#${new URLSearchParams({
            p: "GC",
            a: String(day1Start),
            b: String(day1Start + 30),
            at: String(day1Start + 10),
            c: "rsi_15",
            pins: JSON.stringify({ GC: revB }),
          })}`,
          { waitUntil: "domcontentloaded" },
        );
        await fracPage
          .locator(".decision-readout")
          .getByRole("button", { name: /Pinned/ })
          .waitFor();
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.8, fMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(fracBox.x + fPlotW * 0.15, fMidY, {
          steps: 4,
        });
        await fracPage.mouse.up();
        await fracPage.waitForTimeout(260);
        await fracPage.getByRole("button", { name: /^Tags \(/ }).click();
        await fracPage.getByLabel("Pattern tag").fill("fwd_pin_left");
        await fracPage
          .getByLabel("Pattern note")
          .fill("Forward pan past left pin");
        const saveFwdLeftResp = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "POST" &&
            r.status() === 200,
        );
        await fracPage.getByRole("button", { name: "Tag view end" }).click();
        const fwdLeftAnn = await saveFwdLeftResp.then((r) => r.json());
        if (
          fwdLeftAnn.at !== fwdLeftAnn.end ||
          !(fwdLeftAnn.start > day1Start + 10)
        ) {
          failures.push(
            `forward pan past left pin saved wrong focus (${JSON.stringify(fwdLeftAnn)})`,
          );
        }
        const delFwdLeftResp = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "DELETE" &&
            r.status() === 200,
        );
        await fracPage
          .locator(".ai-ann-row", { hasText: "Forward pan past left pin" })
          .locator(".ai-ann-del")
          .click();
        await delFwdLeftResp;
        await fracPage
          .locator(".ai-drawer")
          .getByRole("button", { name: "Close" })
          .click();

        // (b) Forward pan BEFORE settlement (overlapping window [0,30] -> ~[+15,+45]) +
        //     immediately click `Tag view end`: must record live end (~+45), NOT stale +30,
        //     AND lost-response retry after settlement must reuse the exact same ID!
        await fracPage.goto("about:blank");
        await fracPage.goto(
          `${base}/signals/#${new URLSearchParams({
            p: "GC",
            a: String(day1Start),
            b: String(day1Start + 30),
            c: "rsi_15",
            pins: JSON.stringify({ GC: revB }),
          })}`,
          { waitUntil: "domcontentloaded" },
        );
        await fracPage.getByRole("button", { name: /^Tags \(/ }).click();
        await fracPage.getByLabel("Pattern tag").fill("fwd_overlap");
        await fracPage
          .getByLabel("Pattern note")
          .fill("Pre-settle overlap save");
        const overlapIds = [];
        let dropFirstOverlap = true;
        const interceptOverlapSave = async (route) => {
          if (route.request().method() === "POST") {
            const payload = route.request().postDataJSON();
            overlapIds.push(payload.id);
            if (dropFirstOverlap) {
              dropFirstOverlap = false;
              const resp = await route.fetch();
              await resp.text();
              await route.abort("failed");
              return;
            }
          }
          await route.continue();
        };
        const fracConsoleOrig = expectCompareError;
        expectCompareError = true;
        await fracPage.route(
          "**/api/seconds/annotations*",
          interceptOverlapSave,
        );
        const overlapBox = await fracPage.locator(".plot").boundingBox();
        const oPlotW = overlapBox.width - 64;
        const oMidY = overlapBox.y + overlapBox.height * 0.3;
        await fracPage.mouse.move(overlapBox.x + oPlotW * 0.7, oMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(overlapBox.x + oPlotW * 0.2, oMidY, {
          steps: 2,
        });
        await fracPage.mouse.up();
        await fracPage.getByRole("button", { name: "Tag view end" }).click();
        await fracPage.waitForTimeout(260);
        await fracPage
          .getByLabel("Pattern note")
          .fill("Pre-settle overlap save");
        const retryOverlapResp = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "POST" &&
            r.status() === 200,
        );
        await fracPage.getByRole("button", { name: "Tag view end" }).click();
        const overlapAnn = await retryOverlapResp.then((r) => r.json());
        await fracPage.unroute(
          "**/api/seconds/annotations*",
          interceptOverlapSave,
        );
        expectCompareError = fracConsoleOrig;
        if (
          overlapAnn.at !== overlapAnn.end ||
          overlapAnn.end <= day1Start + 35 ||
          overlapIds.length !== 2 ||
          overlapIds[0] !== overlapIds[1]
        ) {
          failures.push(
            `pre-settlement overlapping forward pan save/retry failed (${JSON.stringify({ overlapAnn, overlapIds })})`,
          );
        }
        const delOverlapResp = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "DELETE" &&
            r.status() === 200,
        );
        await fracPage
          .locator(".ai-ann-row", { hasText: "Pre-settle overlap save" })
          .locator(".ai-ann-del")
          .click();
        await delOverlapResp;
        await fracPage
          .locator(".ai-drawer")
          .getByRole("button", { name: "Close" })
          .click();

        // (c) Forward pan BEFORE settlement into a DISJOINT window ([0, 15] -> ~[+25, +40]) +
        //     immediately click `Tag view end`: must succeed with live end (not 400 on stale +15).
        await fracPage.goto("about:blank");
        await fracPage.goto(
          `${base}/signals/#${new URLSearchParams({
            p: "GC",
            a: String(day1Start),
            b: String(day1Start + 15),
            c: "rsi_15",
            pins: JSON.stringify({ GC: revB }),
          })}`,
          { waitUntil: "domcontentloaded" },
        );
        await fracPage.getByRole("button", { name: /^Tags \(/ }).click();
        await fracPage.getByLabel("Pattern tag").fill("fwd_disjoint");
        await fracPage
          .getByLabel("Pattern note")
          .fill("Pre-settle disjoint save");
        const disBox = await fracPage.locator(".plot").boundingBox();
        const dPlotW = disBox.width - 64;
        const dMidY = disBox.y + disBox.height * 0.3;
        await fracPage.mouse.move(disBox.x + dPlotW * 0.9, dMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(disBox.x + dPlotW * 0.05, dMidY, {
          steps: 2,
        });
        await fracPage.mouse.up();
        await fracPage.mouse.move(disBox.x + dPlotW * 0.9, dMidY);
        await fracPage.mouse.down();
        await fracPage.mouse.move(disBox.x + dPlotW * 0.05, dMidY, {
          steps: 2,
        });
        await fracPage.mouse.up();
        const saveDisjointResp = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "POST" &&
            r.status() === 200,
        );
        await fracPage.getByRole("button", { name: "Tag view end" }).click();
        const disjointAnn = await saveDisjointResp.then((r) => r.json());
        if (
          disjointAnn.start <= day1Start + 15 ||
          disjointAnn.at !== disjointAnn.end
        ) {
          failures.push(
            `pre-settlement disjoint forward pan save failed (${JSON.stringify(disjointAnn)})`,
          );
        }
        const delDisjointResp = fracPage.waitForResponse(
          (r) =>
            r.url().includes("/api/seconds/annotations") &&
            r.request().method() === "DELETE" &&
            r.status() === 200,
        );
        await fracPage
          .locator(".ai-ann-row", { hasText: "Pre-settle disjoint save" })
          .locator(".ai-ann-del")
          .click();
        await delDisjointResp;
        await fracPage
          .locator(".ai-drawer")
          .getByRole("button", { name: "Close" })
          .click();

        // (d) Session jump from Day 2 (with Day 2 pin at +45) back to Day 1 + immediate Copy
        //     for AI during the 220ms animation: must use Day 1 bounds and drop the Day 2 pin!
        await fracPage.goto("about:blank");
        await fracPage.goto(
          `${base}/signals/#${new URLSearchParams({
            p: "GC",
            a: String(day2Start),
            b: String(day2Start + 50),
            at: String(day2Start + 45),
            c: "rsi_15",
            pv: "15",
            pins: JSON.stringify({ GC: revB }),
          })}`,
          { waitUntil: "domcontentloaded" },
        );
        await fracPage
          .locator(".decision-readout")
          .getByRole("button", { name: /Pinned/ })
          .waitFor();
        const sessionJumpInspectReq = fracPage.waitForRequest((req) =>
          req.url().includes("/api/seconds/inspect"),
        );
        await fracPage.getByLabel("Jump to session").selectOption("2021-11-22");
        await fracPage
          .getByRole("button", { name: "Copy for AI", exact: true })
          .click();
        const sessInspectUrl = new URL((await sessionJumpInspectReq).url());
        const sessEnd = Number(sessInspectUrl.searchParams.get("end"));
        const sessAt = sessInspectUrl.searchParams.get("at");
        if (sessEnd > day1Start + 60 || sessAt !== null) {
          failures.push(
            `immediate Copy for AI after Session jump leaked old Day 2 bounds/pin (end=${sessEnd}, at=${sessAt})`,
          );
        }

        // (e) Crossing an Auto display-step threshold (span > 1200s -> step=5s, zoom in to
        //     span < 1200s -> step=1s) BEFORE settlement: Copy for AI must send step=1, and
        //     a pre-settlement Tag save whose response is lost must retry after settlement
        //     with the EXACT same bounds, focus, step=1, pins, pv=15, run, and annotation ID.
        if (replayRunId) {
          const prependLongSession = async (route) => {
            const resp = await route.fetch();
            const json = await resp.json();
            json.sessions = [
              {
                day: "2021-11-21",
                symbol: "GCZ1",
                previous: null,
                pending: null,
                status: "active",
                segments: [[day1Start - 3600, day1Start - 1800]],
              },
              ...json.sessions,
            ];
            await route.fulfill({ response: resp, json });
          };
          await fracPage.route("**/api/seconds/timeline*", prependLongSession);
          const wideAutoUrl = `${base}/signals/#${new URLSearchParams({
            p: "GC",
            a: String(day1Start - 3600),
            b: String(day1Start + 60),
            c: "rsi_15",
            pv: "15",
            run: replayRunId,
            pins: JSON.stringify({ GC: revB }),
          })}`;
          await fracPage.goto("about:blank");
          await fracPage.goto(wideAutoUrl, { waitUntil: "domcontentloaded" });
          await fracPage.getByRole("button", { name: /^Tags \(/ }).click();
          await fracPage.getByLabel("Pattern tag").fill("auto_step_zoom");
          await fracPage
            .getByLabel("Pattern note")
            .fill("Pre-settle zoom step retry");
          const stepPosts = [];
          let dropFirstStepPost = true;
          const interceptStepPost = async (route) => {
            if (route.request().method() === "POST") {
              stepPosts.push(route.request().postDataJSON());
              if (dropFirstStepPost) {
                dropFirstStepPost = false;
                const resp = await route.fetch();
                await resp.text();
                await route.abort("failed");
                return;
              }
            }
            await route.continue();
          };
          const prevExpectErr = expectCompareError;
          expectCompareError = true;
          await fracPage.route(
            "**/api/seconds/annotations*",
            interceptStepPost,
          );
          const zoomBox = await fracPage.locator(".plot").boundingBox();
          const zPlotW = zoomBox.width - 64;
          const zMidY = zoomBox.y + zoomBox.height * 0.3;
          // Starting span is 1860s (Auto step = 5s). Zoom in anchored at the right edge
          // (~600px wheel up -> span < 1000s, Auto step = 1s) WITHOUT waiting 140ms!
          const preZoomInspectReq = fracPage.waitForRequest((req) =>
            req.url().includes("/api/seconds/inspect"),
          );
          await fracPage.mouse.move(zoomBox.x + zPlotW - 2, zMidY);
          await fracPage.mouse.wheel(0, -400);
          await fracPage.mouse.wheel(0, -400);
          await fracPage
            .getByRole("button", { name: "Copy for AI", exact: true })
            .click();
          await fracPage.getByRole("button", { name: "Tag view end" }).click();
          const preZoomInspectUrl = new URL((await preZoomInspectReq).url());
          if (preZoomInspectUrl.searchParams.get("step") !== "1") {
            failures.push(
              `pre-settlement Copy for AI after Auto-step zoom used stale step=${preZoomInspectUrl.searchParams.get("step")} instead of 1`,
            );
          }
          // Wait for chart to settle (step is now settled at 1s), then retry the exact save.
          await fracPage.waitForTimeout(260);
          await fracPage
            .getByLabel("Pattern note")
            .fill("Pre-settle zoom step retry");
          const retryStepResp = fracPage.waitForResponse(
            (r) =>
              r.url().includes("/api/seconds/annotations") &&
              r.request().method() === "POST" &&
              r.status() === 200,
          );
          await fracPage.getByRole("button", { name: "Tag view end" }).click();
          const stepAnn = await retryStepResp.then((r) => r.json());
          await fracPage.unroute(
            "**/api/seconds/annotations*",
            interceptStepPost,
          );
          await fracPage.unroute(
            "**/api/seconds/timeline*",
            prependLongSession,
          );
          expectCompareError = prevExpectErr;
          const stepAnnUrlStep = new URLSearchParams(
            (stepAnn.explorer_url || "").split("#")[1] || "",
          ).get("s");
          if (
            stepPosts.length !== 2 ||
            stepPosts[0].step !== 1 ||
            JSON.stringify(stepPosts[0]) !== JSON.stringify(stepPosts[1]) ||
            stepAnn.step !== 1 ||
            stepAnnUrlStep !== "1" ||
            stepAnn.pivots !== 15 ||
            stepAnn.run !== replayRunId
          ) {
            failures.push(
              `Auto-step zoom pre-settle save/retry mismatch (${JSON.stringify({ stepPosts, stepAnn, stepAnnUrlStep })})`,
            );
          }
          const delStepResp = fracPage.waitForResponse(
            (r) =>
              r.url().includes("/api/seconds/annotations") &&
              r.request().method() === "DELETE" &&
              r.status() === 200,
          );
          await fracPage
            .locator(".ai-ann-row", { hasText: "Pre-settle zoom step retry" })
            .locator(".ai-ann-del")
            .click();
          await delStepResp;
        }
      }
    } finally {
      await fracPage.close();
    }
  }
  await pivotSelect.selectOption("0");
  await page.waitForFunction(
    () => !new URLSearchParams(location.hash.slice(1)).has("pv"),
  );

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

  // Fail the first Find, condition-bearing window, AND condition-bearing pinned point
  // requests with 500, then retry Apply with the identical condition and verify ALL THREE recover.
  let failFindOnce = true;
  let failWinOnce = true;
  let failPointOnce = true;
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
  await page.route("**/api/seconds/point*", async (route) => {
    const u = route.request().url();
    if (failPointOnce && u.includes(revA) && u.includes("where=")) {
      failPointOnce = false;
      await route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({ error: "Simulated point failure" }),
      });
      return;
    }
    await route.continue();
  });

  await applyBtn.click();
  await page.getByLabel("Condition clauses").waitFor();
  await page.getByText(/Simulated find failure/).waitFor();
  await page.getByText(/Simulated window failure/).waitFor();
  await readout.getByText(/Simulated point failure/).waitFor();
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
  const pointRetry = page.waitForResponse(
    (r) =>
      r.url().includes("/api/seconds/point") &&
      r.url().includes(revA) &&
      r.url().includes("where=") &&
      r.status() === 200,
  );
  await page.getByRole("button", { name: "Apply" }).click();
  const [findResp, winResp, pointResp] = await Promise.all([
    findRetry,
    winRetry,
    pointRetry,
  ]);
  const findData = await findResp.json();
  const winData = await winResp.json();
  const pointData = await pointResp.json();
  if (!winData.blocks?.length) {
    failures.push("retried window request returned no blocks");
  }
  if ((await page.getByText(/Simulated window failure/).count()) !== 0) {
    failures.push("window error remained after identical Apply retry");
  }
  if (
    !pointData.point ||
    pointData.point.where_defined !== true ||
    pointData.point.where_match !== true
  ) {
    failures.push(
      `retried pinned point did not recover cleanly: ${JSON.stringify(pointData)}`,
    );
  }
  if ((await readout.getByText(/Simulated point failure/).count()) !== 0) {
    failures.push("pinned point error remained after identical Apply retry");
  }
  await readout.getByText(/Condition: matched/).waitFor();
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

  // 4b. Delayed Next cancelled by Escape, by wheel-zoom, AND by Shift-drag start:
  //     late Next response must NOT restore pin, and a fresh Next afterward works cleanly.
  let delayNextCount = 3;
  let releaseNext;
  let sawDelayedNext;
  let nextSeen = new Promise((resolve) => {
    sawDelayedNext = resolve;
  });
  await page.route("**/api/seconds/find*", async (route) => {
    if (delayNextCount > 0 && route.request().url().includes("step_only=1")) {
      delayNextCount -= 1;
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

  // Now test cancelling a delayed Next via a live chart wheel-zoom gesture.
  nextSeen = new Promise((resolve) => {
    sawDelayedNext = resolve;
  });
  await page.getByRole("button", { name: /Next/ }).click();
  await nextSeen;
  const plotBox = await page.locator(".plot canvas").first().boundingBox();
  if (plotBox) {
    await page.mouse.move(
      plotBox.x + plotBox.width * 0.5,
      plotBox.y + plotBox.height * 0.5,
    );
    await page.mouse.wheel(0, -180);
  }
  releaseNext?.();
  await page.waitForTimeout(150);
  if ((await readout.getByRole("button", { name: /Pinned/ }).count()) !== 0) {
    failures.push(
      "delayed Next response restored Pinned state after chart gesture",
    );
  }

  // Also test cancelling a delayed Next at Shift-drag start.
  nextSeen = new Promise((resolve) => {
    sawDelayedNext = resolve;
  });
  await page.getByRole("button", { name: /Next/ }).click();
  await nextSeen;
  if (plotBox) {
    await page.keyboard.down("Shift");
    await page.mouse.move(
      plotBox.x + plotBox.width * 0.4,
      plotBox.y + plotBox.height * 0.5,
    );
    await page.mouse.down();
    await page.mouse.move(
      plotBox.x + plotBox.width * 0.6,
      plotBox.y + plotBox.height * 0.5,
    );
    releaseNext?.();
    await page.waitForTimeout(150);
    await page.mouse.up();
    await page.keyboard.up("Shift");
  } else {
    releaseNext?.();
  }
  if ((await readout.getByRole("button", { name: /Pinned/ }).count()) !== 0) {
    failures.push(
      "delayed Next response restored Pinned state after Shift-drag start",
    );
  }

  await page.getByLabel("Jump to UTC timestamp").fill("2021-11-22 14:00:01");
  await page.getByLabel("Jump to UTC timestamp").press("Enter");
  await page.getByText(/Pinned 2021-11-22 14:00:01 UTC/).waitFor();
  // Stale flash clears when the user pans/wheels the chart view.
  if (plotBox) {
    await page.mouse.move(
      plotBox.x + plotBox.width * 0.5,
      plotBox.y + plotBox.height * 0.5,
    );
    await page.mouse.wheel(0, -120);
    await page.waitForTimeout(80);
    if (
      (await page.getByText(/Pinned 2021-11-22 14:00:01 UTC/).count()) !== 0
    ) {
      failures.push(
        "stale UTC jump flash did not clear after chart view gesture",
      );
    }
  }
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

  // 5c. Lost-response committed POST & DELETE reconciliation + client-ID idempotency:
  //     (i) Commit POST for Draft A, abort response -> intervening failed validation (400)
  //         and Draft B -> retry Draft A must still send identical ID without duplicating.
  //     (ii) Commit POST for Draft C, abort response (do NOT acknowledge via retry) ->
  //          immediately commit DELETE for Draft C, abort response -> list reconciles ->
  //          saving Draft C again must generate a fresh ID (proving lost DELETE cleared it).
  let lostPostOnce = true;
  let rejectRetryAWith404Once = true;
  let lostPostCOnce = true;
  let lostDeleteCOnce = true;
  let failListAfterDeleteC = false;
  let lostPostDOnce = true;
  let rejectDeleteDWith400Once = true;
  const seenLostPostIds = [];
  const seenDraftCIds = [];
  const seenDraftDIds = [];
  await page.route("**/api/seconds/annotations*", async (route) => {
    const req = route.request();
    if (req.method() === "GET" && failListAfterDeleteC) {
      failListAfterDeleteC = false;
      await route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({ error: "Simulated list reload failure" }),
      });
      return;
    }
    if (req.method() === "POST") {
      const body = req.postDataJSON();
      if (body?.note === "Lost response note") {
        seenLostPostIds.push(body.id);
        if (lostPostOnce) {
          lostPostOnce = false;
          await route.fetch(); // committed on server
          await route.abort("failed"); // lost response
          return;
        }
        if (rejectRetryAWith404Once) {
          rejectRetryAWith404Once = false;
          await route.fulfill({
            status: 404,
            contentType: "application/json",
            body: JSON.stringify({ error: "Dataset temporarily unavailable" }),
          });
          return;
        }
      } else if (body?.note === "Lost post then lost delete") {
        seenDraftCIds.push(body.id);
        if (lostPostCOnce) {
          lostPostCOnce = false;
          await route.fetch(); // committed on server
          await route.abort("failed"); // lost response
          return;
        }
      } else if (body?.note === "Lost post then 400 delete") {
        seenDraftDIds.push(body.id);
        if (lostPostDOnce) {
          lostPostDOnce = false;
          await route.fetch(); // committed on server
          await route.abort("failed"); // lost response
          return;
        }
      }
    } else if (req.method() === "DELETE") {
      const url = new URL(req.url());
      if (
        lostDeleteCOnce &&
        seenDraftCIds[0] &&
        url.searchParams.get("id") === seenDraftCIds[0]
      ) {
        lostDeleteCOnce = false;
        failListAfterDeleteC = true;
        await route.fetch(); // committed delete on server
        await route.abort("failed"); // lost response
        return;
      }
      if (
        rejectDeleteDWith400Once &&
        seenDraftDIds[0] &&
        url.searchParams.get("id") === seenDraftDIds[0]
      ) {
        rejectDeleteDWith400Once = false;
        await route.fulfill({
          status: 400,
          contentType: "application/json",
          body: JSON.stringify({ error: "Simulated pre-delete 400 rejection" }),
        });
        return;
      }
    }
    await route.continue();
  });

  expectCompareError = true;
  await jumpedDrawer.getByLabel("Pattern tag").fill("rsi_hl");
  await jumpedDrawer.getByLabel("Pattern note").fill("Lost response note");
  await jumpedDrawer
    .getByRole("button", { name: /Tag pinned second|Tag view end/ })
    .click();
  // List must reconcile automatically even though POST response was lost!
  await page.getByRole("button", { name: /Tags \(4\)/ }).waitFor();
  await jumpedDrawer.getByText(/Lost response note/).waitFor();

  // Intervening invalid tag attempt (400) and another draft B before retrying A.
  await jumpedDrawer.getByLabel("Pattern tag").fill("bad tag!!");
  await jumpedDrawer.getByLabel("Pattern note").fill("Invalid attempt");
  await jumpedDrawer
    .getByRole("button", { name: /Tag pinned second|Tag view end/ })
    .click();
  await jumpedDrawer.getByText(/Tag must be 1\.\.64 lowercase/i).waitFor();

  await jumpedDrawer.getByLabel("Pattern tag").fill("rsi_hl");
  await jumpedDrawer.getByLabel("Pattern note").fill("Intervening draft B");
  await jumpedDrawer
    .getByRole("button", { name: /Tag pinned second|Tag view end/ })
    .click();
  await page.getByRole("button", { name: /Tags \(5\)/ }).waitFor();
  expectCompareError = false;

  // Retry Draft A after intervening attempts:
  // First retry fails with transient 404 -> must KEEP A's unresolved ID!
  expectCompareError = true;
  await jumpedDrawer.getByLabel("Pattern tag").fill("rsi_hl");
  await jumpedDrawer.getByLabel("Pattern note").fill("Lost response note");
  await jumpedDrawer
    .getByRole("button", { name: /Tag pinned second|Tag view end/ })
    .click();
  await jumpedDrawer.getByText(/Dataset temporarily unavailable/i).waitFor();
  expectCompareError = false;

  // Next retry of Draft A succeeds: must still send same ID and stay at 5 (no duplicate).
  await jumpedDrawer
    .getByRole("button", { name: /Tag pinned second|Tag view end/ })
    .click();
  await jumpedDrawer
    .getByText(/Saved positive example under #rsi_hl/)
    .waitFor();
  if (
    seenLostPostIds.length !== 3 ||
    !seenLostPostIds[0] ||
    seenLostPostIds[0] !== seenLostPostIds[1] ||
    seenLostPostIds[0] !== seenLostPostIds[2]
  ) {
    failures.push(
      `retried save after lost response + 404 retry did not reuse stable id: ${JSON.stringify(seenLostPostIds)}`,
    );
  }
  await page.getByRole("button", { name: /Tags \(5\)/ }).waitFor();

  // Clean up Draft A and Draft B so we start Draft C from 3 items.
  await jumpedDrawer
    .getByRole("button", { name: `Delete annotation ${seenLostPostIds[0]}` })
    .click();
  await page.getByRole("button", { name: /Tags \(4\)/ }).waitFor();
  const listAfterA = await page.evaluate(async () => {
    const r = await fetch("/api/seconds/annotations?product=GC");
    return r.json();
  });
  const draftB = listAfterA.annotations.find(
    (a) => a.note === "Intervening draft B",
  );
  if (draftB) {
    await jumpedDrawer
      .getByRole("button", { name: `Delete annotation ${draftB.id}` })
      .click();
    await page.getByRole("button", { name: /Tags \(3\)/ }).waitFor();
  }

  // (ii) Lost POST for Draft C (never acknowledged via retry) -> lost DELETE -> failed list
  //      reload -> immediate Save attempt must STILL mint a fresh ID (old ID fenced before
  //      reload succeeds) -> Retry reloads cleanly.
  expectCompareError = true;
  await jumpedDrawer.getByLabel("Pattern tag").fill("rsi_hl");
  await jumpedDrawer
    .getByLabel("Pattern note")
    .fill("Lost post then lost delete");
  await jumpedDrawer
    .getByRole("button", { name: /Tag pinned second|Tag view end/ })
    .click();
  await page.getByRole("button", { name: /Tags \(4\)/ }).waitFor();
  await jumpedDrawer
    .getByRole("button", { name: `Delete annotation ${seenDraftCIds[0]}` })
    .click();
  // List reload intentionally failed with 500!
  await page.getByRole("button", { name: /Tags \(!\)/ }).waitFor();
  expectCompareError = false;

  // Save Draft C BEFORE clicking Retry: old ID must already be fenced and NOT reused.
  await jumpedDrawer.getByLabel("Pattern tag").fill("rsi_hl");
  await jumpedDrawer
    .getByLabel("Pattern note")
    .fill("Lost post then lost delete");
  await jumpedDrawer
    .getByRole("button", { name: /Tag pinned second|Tag view end/ })
    .click();
  await page.getByRole("button", { name: /Tags \(4\)/ }).waitFor();
  if (
    seenDraftCIds.length !== 2 ||
    !seenDraftCIds[0] ||
    !seenDraftCIds[1] ||
    seenDraftCIds[0] === seenDraftCIds[1]
  ) {
    failures.push(
      `re-saving after lost POST + lost DELETE + failed reload reused deleted id: ${JSON.stringify(seenDraftCIds)}`,
    );
  }
  await jumpedDrawer
    .getByRole("button", { name: `Delete annotation ${seenDraftCIds[1]}` })
    .click();
  await page.getByRole("button", { name: /Tags \(3\)/ }).waitFor();

  // (iii) Lost POST for Draft D -> pre-delete 400 rejection -> retry Save must STILL reuse
  //       Draft D's original ID and leave exactly 1 row on the server (no duplicate).
  expectCompareError = true;
  await jumpedDrawer.getByLabel("Pattern tag").fill("rsi_hl");
  await jumpedDrawer
    .getByLabel("Pattern note")
    .fill("Lost post then 400 delete");
  await jumpedDrawer
    .getByRole("button", { name: /Tag pinned second|Tag view end/ })
    .click();
  await page.getByRole("button", { name: /Tags \(4\)/ }).waitFor();
  await jumpedDrawer
    .getByRole("button", { name: `Delete annotation ${seenDraftDIds[0]}` })
    .click();
  await jumpedDrawer.getByText(/Simulated pre-delete 400 rejection/i).waitFor();
  expectCompareError = false;

  await jumpedDrawer.getByLabel("Pattern tag").fill("rsi_hl");
  await jumpedDrawer
    .getByLabel("Pattern note")
    .fill("Lost post then 400 delete");
  await jumpedDrawer
    .getByRole("button", { name: /Tag pinned second|Tag view end/ })
    .click();
  await jumpedDrawer
    .getByText(/Saved positive example under #rsi_hl/)
    .waitFor();
  if (
    seenDraftDIds.length !== 2 ||
    !seenDraftDIds[0] ||
    seenDraftDIds[0] !== seenDraftDIds[1]
  ) {
    failures.push(
      `pre-delete 400 rejection did not restore pending id: ${JSON.stringify(seenDraftDIds)}`,
    );
  }
  await page.getByRole("button", { name: /Tags \(4\)/ }).waitFor();
  await jumpedDrawer
    .getByRole("button", { name: `Delete annotation ${seenDraftDIds[0]}` })
    .click();
  await page.getByRole("button", { name: /Tags \(3\)/ }).waitFor();

  // 6. Clipboard & drawer cancellation guards:
  //    (a) delayed Copy for AI interrupted by opening Tags must NOT replace Tags with Snapshot;
  //    (b) with Snapshot open, Copy for AI interrupted by Snapshot's Close must NOT reopen Snapshot;
  //    (c) Build & Copy Markdown interrupted by Close must NOT write clipboard after unmount;
  //    (d) Compare interrupted by toggling a chart input must NOT write clipboard or stay disabled;
  //    (e) fresh Copy for AI with rejecting clipboard opens Snapshot prefilled, and Escape clears it.
  await page.evaluate(() => {
    window.__clipWrites = [];
    window.__rejectClip = true;
    Object.defineProperty(navigator, "clipboard", {
      value: {
        writeText: (text) => {
          window.__clipWrites.push(text);
          return window.__rejectClip
            ? Promise.reject(new Error("denied"))
            : Promise.resolve();
        },
      },
      configurable: true,
    });
  });
  let delayInspectRemaining = 4;
  let releaseInspect;
  let sawInspect;
  let inspectSeen = new Promise((resolve) => {
    sawInspect = resolve;
  });
  await page.route("**/api/seconds/inspect*", async (route) => {
    if (delayInspectRemaining > 0) {
      delayInspectRemaining -= 1;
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
  // (a) Toolbar Copy for AI -> open Tags -> release: must not replace Tags.
  await page.getByRole("button", { name: "Copy for AI", exact: true }).click();
  await inspectSeen;
  await page.getByRole("button", { name: /Tags \(3\)/ }).click();
  await page.getByRole("region", { name: "Pattern Casebook" }).waitFor();
  releaseInspect?.();
  await page.waitForTimeout(150);
  if ((await page.getByRole("region", { name: "AI Snapshot" }).count()) !== 0) {
    failures.push("delayed Copy for AI fallback replaced open Tags drawer");
  }

  // (b) Open Snapshot -> start toolbar Copy for AI -> click Snapshot Close -> release:
  //     must NOT reopen Snapshot or write clipboard.
  await page.evaluate(() => {
    window.__clipWrites = [];
    window.__rejectClip = true;
  });
  await page.getByRole("button", { name: "Snapshot", exact: true }).click();
  const snapDrawer = page.getByRole("region", { name: "AI Snapshot" });
  await snapDrawer.waitFor();
  inspectSeen = new Promise((resolve) => {
    sawInspect = resolve;
  });
  await page.getByRole("button", { name: "Copy for AI", exact: true }).click();
  await inspectSeen;
  await snapDrawer.getByRole("button", { name: "Close" }).click();
  releaseInspect?.();
  await page.waitForTimeout(150);
  if ((await snapDrawer.count()) !== 0) {
    failures.push("delayed Copy for AI reopened Snapshot after Close");
  }
  if ((await page.evaluate(() => window.__clipWrites.length)) !== 0) {
    failures.push("delayed Copy for AI wrote clipboard after Snapshot Close");
  }

  // (c) Open Snapshot -> start Build & Copy Markdown -> click Close -> release:
  //     must NOT write clipboard after unmount.
  await page.evaluate(() => {
    window.__clipWrites = [];
    window.__rejectClip = false;
  });
  await page.getByRole("button", { name: "Snapshot", exact: true }).click();
  await snapDrawer.waitFor();
  inspectSeen = new Promise((resolve) => {
    sawInspect = resolve;
  });
  await snapDrawer
    .getByRole("button", { name: "Build & Copy Markdown" })
    .click();
  await inspectSeen;
  await snapDrawer.getByRole("button", { name: "Close" }).click();
  releaseInspect?.();
  await page.waitForTimeout(150);
  if ((await page.evaluate(() => window.__clipWrites.length)) !== 0) {
    failures.push("SnapshotDrawer wrote clipboard after unmount");
  }

  // (c2) Open Snapshot -> start delayed Build & Copy Markdown -> click toolbar Copy for AI:
  //      toolbar Copy for AI must cancel drawer build, leave drawer button re-enabled, and
  //      only write clipboard once.
  await page.evaluate(() => {
    window.__clipWrites = [];
    window.__rejectClip = false;
  });
  await page.getByRole("button", { name: "Snapshot", exact: true }).click();
  await snapDrawer.waitFor();
  inspectSeen = new Promise((resolve) => {
    sawInspect = resolve;
  });
  await snapDrawer
    .getByRole("button", { name: "Build & Copy Markdown" })
    .click();
  await inspectSeen;
  await page.getByRole("button", { name: "Copy for AI", exact: true }).click();
  await page.getByText("Copied AI snapshot!").waitFor();
  releaseInspect?.();
  await page.waitForTimeout(150);
  if ((await page.evaluate(() => window.__clipWrites.length)) !== 1) {
    failures.push(
      `unified copy cancellation expected 1 clipboard write, saw ${await page.evaluate(() => window.__clipWrites.length)}`,
    );
  }
  if (
    await snapDrawer
      .getByRole("button", { name: "Build & Copy Markdown" })
      .isDisabled()
  ) {
    failures.push(
      "SnapshotDrawer button stayed disabled after toolbar Copy for AI cancelled it",
    );
  }

  // (c3) Build snapshot #1 -> start delayed build #2 -> click Copy CLI command while
  //      build #2 is in flight -> button must immediately leave "Building…" and allow build #3.
  await snapDrawer
    .getByRole("button", { name: "Build & Copy Markdown" })
    .click();
  await snapDrawer.getByRole("button", { name: "Copy CLI command" }).waitFor();
  delayInspectRemaining = 1;
  inspectSeen = new Promise((resolve) => {
    sawInspect = resolve;
  });
  await snapDrawer
    .getByRole("button", { name: "Build & Copy Markdown" })
    .click();
  await inspectSeen;
  await snapDrawer.getByRole("button", { name: "Copy CLI command" }).click();
  await snapDrawer.getByText("Copied CLI command.").waitFor();
  if (
    await snapDrawer
      .getByRole("button", { name: "Build & Copy Markdown" })
      .isDisabled()
  ) {
    failures.push(
      "SnapshotDrawer button stayed stuck on Building… after Copy CLI command",
    );
  }
  releaseInspect?.();
  await page.waitForTimeout(100);
  // Building again after CLI copy cancellation must succeed cleanly.
  await snapDrawer
    .getByRole("button", { name: "Build & Copy Markdown" })
    .click();
  await snapDrawer
    .getByText("Copied Markdown snapshot to clipboard.")
    .waitFor();
  await snapDrawer.getByRole("button", { name: "Close" }).click();

  // (d) Open Tags -> start delayed Compare -> toggle chart input -> release:
  //     must NOT write clipboard, must hide preview, and must re-enable Compare.
  await page.evaluate(() => {
    window.__clipWrites = [];
    window.__rejectClip = false;
  });
  let delayCompareOnce = true;
  let releaseComp;
  let sawComp;
  const compSeen = new Promise((resolve) => {
    sawComp = resolve;
  });
  await page.route("**/api/seconds/annotations/compare*", async (route) => {
    if (delayCompareOnce) {
      delayCompareOnce = false;
      sawComp();
      await new Promise((resolve) => {
        releaseComp = resolve;
      });
      await route.continue().catch(() => {});
      return;
    }
    await route.continue();
  });
  await page.getByRole("button", { name: /Tags \(3\)/ }).click();
  const tagsForComp = page.getByRole("region", { name: "Pattern Casebook" });
  await tagsForComp.waitFor();
  const compBtnForGuard = tagsForComp.getByRole("button", {
    name: /Compare #rsi_hl/,
  });
  await compBtnForGuard.click();
  await compSeen;
  // Toggle an input in the sidebar so `selected` changes while Compare is in flight.
  const allInputs = page.getByRole("region", { name: "All inputs" });
  await allInputs.getByRole("checkbox", { name: /rsi_15/ }).click();
  releaseComp?.();
  await page.waitForTimeout(150);
  if ((await page.evaluate(() => window.__clipWrites.length)) !== 0) {
    failures.push("stale Compare wrote clipboard after chart inputs changed");
  }
  if (await compBtnForGuard.isDisabled()) {
    failures.push("Compare stayed disabled after chart inputs cancelled it");
  }
  // Restore rsi_15 selection and close Tags.
  await allInputs.getByRole("checkbox", { name: /rsi_15/ }).click();
  await tagsForComp.getByRole("button", { name: "Close" }).click();

  // (e) Fresh Copy for AI with rejecting clipboard opens Snapshot prefilled, and Escape clears it.
  await page.evaluate(() => {
    window.__clipWrites = [];
    window.__rejectClip = true;
  });
  await page.getByRole("button", { name: "Copy for AI", exact: true }).click();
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

  // 7. VLine priority ordering (coincident and nearby markers on live canvas):
  //    Inject a calendar event slightly before (nearby) and at (coincident with) the pinned
  //    timestamp, plus a distant event. Higher-priority Pinned must paint on top and win
  //    overlapping label space over both the coincident and earlier nearby events.
  await page.keyboard.press("Escape");
  await page.getByLabel("Jump to UTC timestamp").fill("2021-11-22 14:00:45");
  await page.getByLabel("Jump to UTC timestamp").press("Enter");
  await page.getByText(/Pinned 2021-11-22 14:00:45 UTC/).waitFor();
  const pinnedSec = day1Start + 45;
  await page.route("**/api/seconds/events*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        edition: "test",
        events: [
          [pinnedSec - 1, "NearbyEvent", "macro", "scheduled"],
          [pinnedSec, "CoincidentEvent", "macro", "scheduled"],
          [pinnedSec - 40, "DistantEvent", "macro", "scheduled"],
        ],
        omitted: {},
      }),
    });
  });
  await page.evaluate(() => {
    window.__vlineTexts = [];
    window.__vlineStrokes = [];
    const origFill = CanvasRenderingContext2D.prototype.fillText;
    const origStroke = CanvasRenderingContext2D.prototype.stroke;
    const origMoveTo = CanvasRenderingContext2D.prototype.moveTo;
    let lastMoveX = null;
    CanvasRenderingContext2D.prototype.moveTo = function (x, y) {
      lastMoveX = x;
      return origMoveTo.call(this, x, y);
    };
    CanvasRenderingContext2D.prototype.fillText = function (
      text,
      x,
      y,
      ...rest
    ) {
      window.__vlineTexts.push({ text: String(text), x });
      return origFill.call(this, text, x, y, ...rest);
    };
    CanvasRenderingContext2D.prototype.stroke = function (...rest) {
      window.__vlineStrokes.push({
        color: String(this.strokeStyle).toLowerCase(),
        x: lastMoveX,
      });
      return origStroke.call(this, ...rest);
    };
  });
  // Toggle Events off and back on to force a fresh fetch + chart redraw with our injected events.
  const eventsBtn = page.getByRole("checkbox", { name: "Events" });
  await eventsBtn.click();
  await page.evaluate(() => {
    window.__vlineTexts = [];
    window.__vlineStrokes = [];
  });
  await eventsBtn.click();
  await page.waitForTimeout(250);
  const vlineCheck = await page.evaluate(() => {
    const texts = window.__vlineTexts.map((e) => e.text);
    const strokes = window.__vlineStrokes;
    const pinnedIdx = strokes.findLastIndex((s) => s.color === "#a3dcca");
    const eventIdx = strokes.findLastIndex(
      (s) => s.color.includes("137, 183, 232") || s.color === "#89b7e866",
    );
    return {
      hasPinned: texts.includes("Pinned"),
      hasNearbyEvent: texts.includes("NearbyEvent"),
      hasCoincidentEvent: texts.includes("CoincidentEvent"),
      hasDistantEvent: texts.includes("DistantEvent"),
      pinnedIdx,
      eventIdx,
    };
  });
  if (!vlineCheck.hasPinned) {
    failures.push(
      `VLine priority check: Pinned label missing (${JSON.stringify(vlineCheck)})`,
    );
  }
  if (vlineCheck.hasCoincidentEvent) {
    failures.push(
      "VLine priority check: CoincidentEvent label overlapped Pinned",
    );
  }
  if (vlineCheck.hasNearbyEvent) {
    failures.push(
      "VLine priority check: earlier NearbyEvent stole label from Pinned",
    );
  }
  if (!vlineCheck.hasDistantEvent) {
    failures.push(
      "VLine priority check: non-overlapping DistantEvent label was omitted",
    );
  }
  if (
    vlineCheck.pinnedIdx < 0 ||
    vlineCheck.eventIdx < 0 ||
    vlineCheck.pinnedIdx <= vlineCheck.eventIdx
  ) {
    failures.push(
      `VLine priority check: Pinned stroke did not paint after Event stroke (${JSON.stringify(vlineCheck)})`,
    );
  }

  // Unpin so Annotation (#rsi_hl, priority 2) competes directly against CoincidentEvent and
  // earlier NearbyEvent (priority 1): Annotation must win label space and paint on top.
  await page.evaluate(() => {
    window.__vlineTexts = [];
    window.__vlineStrokes = [];
  });
  await page.keyboard.press("Escape");
  await page.waitForTimeout(200);
  const annVlineCheck = await page.evaluate(() => {
    const texts = window.__vlineTexts.map((e) => e.text);
    const strokes = window.__vlineStrokes;
    const annIdx = strokes.findLastIndex(
      (s) => s.color.includes("112, 206, 177") || s.color === "#70ceb1cc",
    );
    const eventIdx = strokes.findLastIndex(
      (s) => s.color.includes("137, 183, 232") || s.color === "#89b7e866",
    );
    return {
      hasAnn: texts.includes("#rsi_hl"),
      hasNearbyEvent: texts.includes("NearbyEvent"),
      hasCoincidentEvent: texts.includes("CoincidentEvent"),
      hasDistantEvent: texts.includes("DistantEvent"),
      annIdx,
      eventIdx,
    };
  });
  if (!annVlineCheck.hasAnn) {
    failures.push(
      `VLine priority check: Annotation label missing after unpin (${JSON.stringify(annVlineCheck)})`,
    );
  }
  if (annVlineCheck.hasCoincidentEvent || annVlineCheck.hasNearbyEvent) {
    failures.push(
      `VLine priority check: Event stole label from Annotation (${JSON.stringify(annVlineCheck)})`,
    );
  }
  if (!annVlineCheck.hasDistantEvent) {
    failures.push(
      "VLine priority check: DistantEvent label missing after unpin",
    );
  }
  if (
    annVlineCheck.annIdx < 0 ||
    annVlineCheck.eventIdx < 0 ||
    annVlineCheck.annIdx <= annVlineCheck.eventIdx
  ) {
    failures.push(
      `VLine priority check: Annotation stroke did not paint after Event stroke (${JSON.stringify(annVlineCheck)})`,
    );
  }

  // 8. Pre-sidecar Pivot hint (currently on revA which has no pivots.npz) & Replay Trade overlays:
  const revAPivotResp = page.waitForResponse(
    (r) =>
      r.url().includes("/api/seconds/pivots") &&
      r.url().includes("frame=15") &&
      r.url().includes("series=price") &&
      r.status() === 200,
  );
  await page.getByLabel("Pivot overlay").selectOption("15");
  const revAPivData = await revAPivotResp.then((r) => r.json());
  if (revAPivData.available !== false) {
    failures.push(
      `expected pre-sidecar revA pivots available=false, got ${JSON.stringify(revAPivData)}`,
    );
  }
  await page.getByText(/Pivots unavailable on this dataset revision/).waitFor();
  await page.getByLabel("Pivot overlay").selectOption("0");

  if (replayRunId) {
    const replaySelect = page.getByLabel("Replay run");
    // Currently viewing revA while replayRunId is pinned to revB: Explorer must block mismatched
    // overlays/navigation and offer to open the run on its frozen pins.
    const mismatchMetaResp = page.waitForResponse(
      (r) =>
        r.url().includes("/api/seconds/trades") &&
        r.url().includes(`run=${replayRunId}`) &&
        r.url().includes("meta=1") &&
        r.status() === 200,
    );
    await page.evaluate(() => {
      window.__vlineTexts = [];
    });
    await replaySelect.selectOption(replayRunId);
    const metaData = await mismatchMetaResp.then((r) => r.json());
    if (metaData.total_trades < 1 || metaData.equity_t.length !== 2) {
      failures.push(
        `unexpected replay meta payload: ${JSON.stringify(metaData)}`,
      );
    }
    await page.getByText("Replay uses different dataset pins").waitFor();
    const openOnPinsBtn = page.getByRole("button", {
      name: "Open on run pins",
    });
    await openOnPinsBtn.waitFor();
    const nextTradeBtn = page.getByRole("button", { name: /Trade ▶/ });
    const prevTradeBtn = page.getByRole("button", { name: /◀ Trade/ });
    if (
      (await nextTradeBtn.count()) !== 0 ||
      (await prevTradeBtn.count()) !== 0
    ) {
      failures.push(
        "Trade step buttons appeared while replay run pins mismatched current timeline",
      );
    }
    await page.waitForTimeout(150);
    const mismatchedEquityRendered = await page.evaluate(() =>
      window.__vlineTexts.some((e) =>
        e.text.includes("Replay Equity (net ticks)"),
      ),
    );
    if (mismatchedEquityRendered) {
      failures.push(
        "Replay Equity pane was drawn despite mismatched dataset pins",
      );
    }

    // Reopen the run on its frozen revB pins and verify overlays, stepping, and equity work.
    const matchingTradesResp = page.waitForResponse(
      (r) =>
        r.url().includes("/api/seconds/trades") &&
        r.url().includes(`run=${replayRunId}`) &&
        r.url().includes("meta=0") &&
        r.status() === 200,
    );
    await openOnPinsBtn.click();
    const windowTradesData = await matchingTradesResp.then((r) => r.json());
    if (
      windowTradesData.trades.length < 1 ||
      windowTradesData.equity_t.length !== 0
    ) {
      failures.push(
        `unexpected replay window-only payload: ${JSON.stringify(windowTradesData)}`,
      );
    }
    await page.waitForFunction(
      ([rid, expectedRev]) => {
        const h = new URLSearchParams(location.hash.slice(1));
        const pins = JSON.parse(h.get("pins") || "{}");
        return h.get("run") === rid && pins.GC === expectedRev;
      },
      [replayRunId, revB],
    );
    await nextTradeBtn.waitFor();
    await prevTradeBtn.waitFor();
    await page.evaluate(() => {
      window.__vlineTexts = [];
    });
    await nextTradeBtn.click();
    await page.getByText(/Trade 1 of 2 · GCZ1/).waitFor();
    await readout.getByText("14:00:10").waitFor();
    await page.waitForTimeout(150);
    const equityRendered = await page.evaluate(() =>
      window.__vlineTexts.some((e) =>
        e.text.includes("Replay Equity (net ticks)"),
      ),
    );
    if (!equityRendered) {
      failures.push(
        "Replay Equity (net ticks) pane title was not drawn on matching pins",
      );
    }
    const initialBracketsLegendRendered = await page.evaluate(() =>
      window.__vlineTexts.some((e) => e.text.includes("initial brackets")),
    );
    if (!initialBracketsLegendRendered) {
      failures.push(
        "Price pane legend did not identify stop/target boxes as initial brackets",
      );
    }

    // Simulate server rejection after initial load (e.g. manifest removed), pending second pan
    // while still invalid, failed retry, and restoration: Explorer must immediately invalidate
    // equity/navigation on rejection, keep controls hidden while a subsequent window fetch is
    // pending or fails, and recover only after a matching version succeeds.
    expectCompareError = true;
    let holdNextWindow = false;
    let releaseHeldWindow;
    let sawHeldWindow;
    let heldWindowSeen = new Promise((resolve) => {
      sawHeldWindow = resolve;
    });
    const rejectTrades = async (route) => {
      if (holdNextWindow && route.request().url().includes("meta=0")) {
        holdNextWindow = false;
        sawHeldWindow();
        await new Promise((resolve) => {
          releaseHeldWindow = resolve;
        });
      }
      await route.fulfill({
        status: 404,
        contentType: "application/json",
        body: JSON.stringify({ error: "Pinned dataset manifest not found" }),
      });
    };
    await page.route("**/api/seconds/trades*", rejectTrades);
    await page.evaluate(() => {
      window.__vlineTexts = [];
    });
    // Pan #1 triggers a fresh meta=0 window request that fails on the server.
    const replayPlotBox = await page.locator(".plot").boundingBox();
    if (replayPlotBox) {
      const rx = replayPlotBox.x + replayPlotBox.width * 0.5;
      const ry = replayPlotBox.y + replayPlotBox.height * 0.3;
      await page.mouse.move(rx, ry);
      await page.mouse.down();
      await page.mouse.move(rx - 40, ry, { steps: 3 });
      await page.mouse.up();
    }
    await page.getByText(/Pinned dataset manifest not found/).waitFor();
    const retryBtn = page.getByRole("button", { name: "Retry replay" });
    await retryBtn.waitFor();
    if (
      (await nextTradeBtn.count()) !== 0 ||
      (await prevTradeBtn.count()) !== 0
    ) {
      failures.push(
        "Trade step buttons stayed visible after server rejected replay window",
      );
    }
    // Pan #2 while manifest is still missing: hold the second meta=0 request pending and assert
    // that controls and equity stay hidden (never reopening on pending replayWindow === null).
    holdNextWindow = true;
    heldWindowSeen = new Promise((resolve) => {
      sawHeldWindow = resolve;
    });
    await page.evaluate(() => {
      window.__vlineTexts = [];
    });
    if (replayPlotBox) {
      const rx = replayPlotBox.x + replayPlotBox.width * 0.5;
      const ry = replayPlotBox.y + replayPlotBox.height * 0.3;
      await page.mouse.move(rx, ry);
      await page.mouse.down();
      await page.mouse.move(rx + 40, ry, { steps: 3 });
      await page.mouse.up();
    }
    await heldWindowSeen;
    await page.waitForTimeout(100);
    if ((await nextTradeBtn.count()) !== 0) {
      failures.push(
        "Trade step buttons reopened while subsequent replay window fetch was pending",
      );
    }
    const pendingEquityDrawn = await page.evaluate(() =>
      window.__vlineTexts.some((e) =>
        e.text.includes("Replay Equity (net ticks)"),
      ),
    );
    if (pendingEquityDrawn) {
      failures.push(
        "Replay Equity pane reopened while subsequent replay window fetch was pending",
      );
    }
    releaseHeldWindow?.();
    await retryBtn.waitFor();
    await page.evaluate(() => {
      window.__vlineTexts = [];
    });
    // Failed retry while still rejected must keep equity & nav cleared.
    await retryBtn.click();
    await page.waitForTimeout(150);
    if ((await nextTradeBtn.count()) !== 0) {
      failures.push("Trade step buttons reappeared during failed replay retry");
    }
    const rejectedEquityDrawn = await page.evaluate(() =>
      window.__vlineTexts.some((e) =>
        e.text.includes("Replay Equity (net ticks)"),
      ),
    );
    if (rejectedEquityDrawn) {
      failures.push(
        "Replay Equity pane stayed drawn after server rejected replay",
      );
    }

    // Restore valid server responses and retry -> equity and trade navigation must recover.
    await page.unroute("**/api/seconds/trades*", rejectTrades);
    expectCompareError = false;
    const recoveredWindowResp = page.waitForResponse(
      (r) =>
        r.url().includes("/api/seconds/trades") &&
        r.url().includes(`run=${replayRunId}`) &&
        r.url().includes("meta=0") &&
        r.status() === 200,
    );
    await page.evaluate(() => {
      window.__vlineTexts = [];
    });
    await retryBtn.click();
    await recoveredWindowResp;
    await nextTradeBtn.waitFor();
    await prevTradeBtn.waitFor();
    await page.waitForTimeout(150);
    const recoveredEquityRendered = await page.evaluate(() =>
      window.__vlineTexts.some((e) =>
        e.text.includes("Replay Equity (net ticks)"),
      ),
    );
    if (!recoveredEquityRendered) {
      failures.push(
        "Replay Equity pane did not recover after server restoration and retry",
      );
    }

    await page.getByLabel("Replay run").selectOption("");
    await page.waitForFunction(
      () => !new URLSearchParams(location.hash.slice(1)).has("run"),
    );
    if ((await nextTradeBtn.count()) !== 0) {
      failures.push(
        "Trade step buttons remained visible after turning Replay off",
      );
    }

    // Reopen the SAME run at the same viewport while holding its fresh requests pending and then
    // rejecting them: stale cached state from before Replay was turned off must NOT flash back.
    expectCompareError = true;
    let holdReopen = true;
    let releaseReopen;
    let sawReopen;
    const reopenSeen = new Promise((resolve) => {
      sawReopen = resolve;
    });
    const blockReopen = async (route) => {
      if (holdReopen) {
        holdReopen = false;
        sawReopen();
        await new Promise((resolve) => {
          releaseReopen = resolve;
        });
      }
      await route.fulfill({
        status: 404,
        contentType: "application/json",
        body: JSON.stringify({ error: "Pinned dataset manifest not found" }),
      });
    };
    await page.route("**/api/seconds/trades*", blockReopen);
    await page.evaluate(() => {
      window.__vlineTexts = [];
    });
    await page.getByLabel("Replay run").selectOption(replayRunId);
    await reopenSeen;
    await page.waitForTimeout(100);
    if ((await nextTradeBtn.count()) !== 0) {
      failures.push(
        "Stale trade buttons flashed back while reopened replay request was pending",
      );
    }
    const staleReopenEquity = await page.evaluate(() =>
      window.__vlineTexts.some((e) =>
        e.text.includes("Replay Equity (net ticks)"),
      ),
    );
    if (staleReopenEquity) {
      failures.push(
        "Stale Replay Equity pane flashed back while reopened replay request was pending",
      );
    }
    releaseReopen?.();
    await page.getByText(/Pinned dataset manifest not found/).waitFor();
    await retryBtn.waitFor();
    await page.unroute("**/api/seconds/trades*", blockReopen);
    expectCompareError = false;
    const reopenRecoveredWindow = page.waitForResponse(
      (r) =>
        r.url().includes("/api/seconds/trades") &&
        r.url().includes(`run=${replayRunId}`) &&
        r.url().includes("meta=0") &&
        r.status() === 200,
    );
    await retryBtn.click();
    await reopenRecoveredWindow;
    await nextTradeBtn.waitFor();

    // Simulate a replacement ledger with updated trade count (3) and net ticks (+4.5t): when
    // Explorer sees the new version on pan, it must refresh BOTH trades and `/api/seconds/runs`
    // so the Replay picker option agrees with the refreshed equity curve.
    const replacedVersion = "replaced-ledger-v2";
    const replacedTradeList = [
      {
        decision_t: day1Start + 10,
        entry_t: day1Start + 10,
        exit_t: day1Start + 20,
        side: 1,
        entry_price: 1800.5,
        exit_price: 1800.9,
        stop_price: 1800.3,
        target_price: 1800.9,
        net_ticks: 3.5,
        gross_ticks: 4.0,
        exit_reason: "target",
        ambiguous: false,
        crossed_unknown: false,
        symbol: "GCZ1",
        day: "2021-11-22",
      },
      {
        decision_t: day1Start + 30,
        entry_t: day1Start + 30,
        exit_t: day1Start + 40,
        side: 1,
        entry_price: 1801.5,
        exit_price: 1801.3,
        stop_price: 1801.3,
        target_price: 1801.9,
        net_ticks: -2.5,
        gross_ticks: -2.0,
        exit_reason: "stop",
        ambiguous: false,
        crossed_unknown: false,
        symbol: "GCZ1",
        day: "2021-11-22",
      },
      {
        decision_t: day1Start + 45,
        entry_t: day1Start + 45,
        exit_t: day1Start + 55,
        side: 1,
        entry_price: 1802.0,
        exit_price: 1802.4,
        stop_price: 1801.8,
        target_price: 1802.4,
        net_ticks: 3.5,
        gross_ticks: 4.0,
        exit_reason: "target",
        ambiguous: false,
        crossed_unknown: false,
        symbol: "GCZ1",
        day: "2021-11-22",
      },
    ];
    const serveReplacedTrades = async (route) => {
      const url = new URL(route.request().url());
      const isMeta = url.searchParams.get("meta") === "1";
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          run_id: replayRunId,
          version: replacedVersion,
          product: "GC",
          condition: "rsi_low_class_15 = 1",
          run_start: "2021-11-22",
          run_end: "2021-11-22",
          start: isMeta ? null : day1Start,
          end: isMeta ? null : day1Start + 60,
          side: 1,
          horizon_seconds: 10,
          pins: { GC: revB },
          total_trades: 3,
          truncated: false,
          trades: isMeta ? [] : replacedTradeList,
          equity_t: isMeta
            ? [day1Start + 20, day1Start + 40, day1Start + 55]
            : [],
          equity_net_ticks: isMeta ? [3.5, 1.0, 4.5] : [],
          trade_entry_t: isMeta
            ? [day1Start + 10, day1Start + 30, day1Start + 45]
            : [],
          trade_exit_t: isMeta
            ? [day1Start + 20, day1Start + 40, day1Start + 55]
            : [],
          trade_symbols: isMeta ? ["GCZ1", "GCZ1", "GCZ1"] : [],
        }),
      });
    };
    const serveReplacedRuns = async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          product: "GC",
          runs: [
            {
              id: replayRunId,
              version: replacedVersion,
              product: "GC",
              condition: "rsi_low_class_15 = 1",
              start: "2021-11-22",
              end: "2021-11-22",
              horizon_seconds: 10,
              side: 1,
              trades: 3,
              total_trades: 3,
              net_ticks: 4.5,
              gross_ticks: 6.0,
              win_rate: 2 / 3,
              exit_reasons: { target: 2, stop: 1, time: 0 },
              stop_vol: 1.0,
              target_vol: 2.0,
              pins: { GC: revB },
            },
          ],
        }),
      });
    };
    await page.route("**/api/seconds/trades*", serveReplacedTrades);
    await page.route("**/api/seconds/runs*", serveReplacedRuns);
    const refreshedRunsResp = page.waitForResponse(
      (r) => r.url().includes("/api/seconds/runs") && r.status() === 200,
    );
    if (replayPlotBox) {
      const rx = replayPlotBox.x + replayPlotBox.width * 0.5;
      const ry = replayPlotBox.y + replayPlotBox.height * 0.3;
      await page.mouse.move(rx, ry);
      await page.mouse.down();
      await page.mouse.move(rx - 30, ry, { steps: 3 });
      await page.mouse.up();
    }
    await refreshedRunsResp;
    await page.waitForFunction((rid) => {
      const sel = document.querySelector('select[aria-label="Replay run"]');
      const opt = sel
        ? Array.from(sel.options).find((o) => o.value === rid)
        : null;
      return Boolean(
        opt &&
          opt.textContent?.includes("3t") &&
          opt.textContent?.includes("+4.5t"),
      );
    }, replayRunId);
    await nextTradeBtn.waitFor();
    await page.evaluate(() => {
      window.__vlineTexts = [];
    });
    await page.waitForTimeout(150);
    await nextTradeBtn.click();
    await page.getByText(/Trade \d+ of 3 · GCZ1/).waitFor();
    await page.unroute("**/api/seconds/trades*", serveReplacedTrades);
    await page.unroute("**/api/seconds/runs*", serveReplacedRuns);

    // Complete A -> B -> fail -> retry to restored A -> B again cycle: guard must NOT suppress
    // the second transition back to B or leave the chart stuck on "refreshing…".
    expectCompareError = true;
    const failOnceTrades = async (route) => {
      await route.fulfill({
        status: 404,
        contentType: "application/json",
        body: JSON.stringify({ error: "Pinned dataset manifest not found" }),
      });
    };
    await page.route("**/api/seconds/trades*", failOnceTrades);
    if (replayPlotBox) {
      const rx = replayPlotBox.x + replayPlotBox.width * 0.5;
      const ry = replayPlotBox.y + replayPlotBox.height * 0.3;
      await page.mouse.move(rx, ry);
      await page.mouse.wheel(0, -240);
    }
    await page.getByText(/Pinned dataset manifest not found/).waitFor();
    await retryBtn.waitFor();
    await page.unroute("**/api/seconds/trades*", failOnceTrades);
    expectCompareError = false;
    const restoredAResp = page.waitForResponse(
      (r) =>
        r.url().includes("/api/seconds/trades") &&
        r.url().includes(`run=${replayRunId}`) &&
        r.url().includes("meta=0") &&
        r.status() === 200,
    );
    await retryBtn.click();
    await restoredAResp;
    await nextTradeBtn.waitFor();
    // Now publish B (same replacedVersion) a SECOND time and zoom out: must refresh cleanly to 3t!
    await page.route("**/api/seconds/trades*", serveReplacedTrades);
    await page.route("**/api/seconds/runs*", serveReplacedRuns);
    const secondBRunsResp = page.waitForResponse(
      (r) => r.url().includes("/api/seconds/runs") && r.status() === 200,
    );
    if (replayPlotBox) {
      const rx = replayPlotBox.x + replayPlotBox.width * 0.5;
      const ry = replayPlotBox.y + replayPlotBox.height * 0.3;
      await page.mouse.move(rx, ry);
      await page.mouse.wheel(0, 240);
    }
    await secondBRunsResp;
    await nextTradeBtn.waitFor();
    await page.waitForFunction((rid) => {
      const sel = document.querySelector('select[aria-label="Replay run"]');
      const opt = sel
        ? Array.from(sel.options).find((o) => o.value === rid)
        : null;
      return Boolean(
        opt &&
          opt.textContent?.includes("3t") &&
          opt.textContent?.includes("+4.5t"),
      );
    }, replayRunId);
    await page.unroute("**/api/seconds/trades*", serveReplacedTrades);
    await page.unroute("**/api/seconds/runs*", serveReplacedRuns);

    await page.getByLabel("Replay run").selectOption("");
    await page.waitForFunction(
      () => !new URLSearchParams(location.hash.slice(1)).has("run"),
    );

    // Off -> replace -> reselect same run: picker currently shows 3t · +4.5t (v2). Replace the
    // server payload with 4t · +6.0t (v3, with an out-of-range fill at 1830.0) while Replay is
    // Off, then reselect. Explorer must sync `/runs` on catalog version mismatch AND scale Price
    // to include the out-of-range fill.
    const replacedV3 = "replaced-ledger-v3";
    const v3Trades = [
      ...replacedTradeList,
      {
        decision_t: day1Start + 50,
        entry_t: day1Start + 50,
        exit_t: day1Start + 58,
        side: 1,
        entry_price: 1830.0,
        exit_price: 1831.5,
        stop_price: 1829.0,
        target_price: 1831.5,
        net_ticks: 1.5,
        gross_ticks: 2.0,
        exit_reason: "target",
        ambiguous: false,
        crossed_unknown: false,
        symbol: "GCZ1",
        day: "2021-11-22",
      },
    ];
    const serveV3Trades = async (route) => {
      const url = new URL(route.request().url());
      const isMeta = url.searchParams.get("meta") === "1";
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          run_id: replayRunId,
          version: replacedV3,
          product: "GC",
          condition: "rsi_low_class_15 = 1",
          run_start: "2021-11-22",
          run_end: "2021-11-22",
          start: isMeta ? null : day1Start,
          end: isMeta ? null : day1Start + 60,
          side: 1,
          horizon_seconds: 10,
          pins: { GC: revB },
          total_trades: 4,
          truncated: false,
          trades: isMeta ? [] : v3Trades,
          equity_t: isMeta
            ? [day1Start + 20, day1Start + 40, day1Start + 55, day1Start + 58]
            : [],
          equity_net_ticks: isMeta ? [3.5, 1.0, 4.5, 6.0] : [],
          trade_entry_t: isMeta
            ? [day1Start + 10, day1Start + 30, day1Start + 45, day1Start + 50]
            : [],
          trade_exit_t: isMeta
            ? [day1Start + 20, day1Start + 40, day1Start + 55, day1Start + 58]
            : [],
          trade_symbols: isMeta ? ["GCZ1", "GCZ1", "GCZ1", "GCZ1"] : [],
        }),
      });
    };
    const serveV3Runs = async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          product: "GC",
          runs: [
            {
              id: replayRunId,
              version: replacedV3,
              product: "GC",
              condition: "rsi_low_class_15 = 1",
              start: "2021-11-22",
              end: "2021-11-22",
              horizon_seconds: 10,
              side: 1,
              trades: 4,
              total_trades: 4,
              net_ticks: 6.0,
              gross_ticks: 8.0,
              win_rate: 0.75,
              exit_reasons: { target: 3, stop: 1, time: 0 },
              stop_vol: 1.0,
              target_vol: 2.0,
              pins: { GC: revB },
            },
          ],
        }),
      });
    };
    await page.route("**/api/seconds/trades*", serveV3Trades);
    await page.route("**/api/seconds/runs*", serveV3Runs);
    const v3RunsResp = page.waitForResponse(
      (r) => r.url().includes("/api/seconds/runs") && r.status() === 200,
    );
    await page.evaluate(() => {
      window.__vlineTexts = [];
    });
    await page.getByLabel("Replay run").selectOption(replayRunId);
    await v3RunsResp;
    await page.waitForFunction((rid) => {
      const sel = document.querySelector('select[aria-label="Replay run"]');
      const opt = sel
        ? Array.from(sel.options).find((o) => o.value === rid)
        : null;
      return Boolean(
        opt &&
          opt.textContent?.includes("4t") &&
          opt.textContent?.includes("+6.0t"),
      );
    }, replayRunId);
    await nextTradeBtn.waitFor();
    await page.waitForTimeout(150);
    const fillScaledYAxis = await page.evaluate(() =>
      window.__vlineTexts.some((e) => {
        const n = Number(e.text);
        return Number.isFinite(n) && n >= 1825 && n <= 1840;
      }),
    );
    if (!fillScaledYAxis) {
      failures.push(
        "Out-of-range same-delivery replay fill (1830.0) did not expand Price y-axis scale",
      );
    }
    await nextTradeBtn.click();
    await page.getByText(/Trade \d+ of 4 · GCZ1/).waitFor();
    await page.unroute("**/api/seconds/trades*", serveV3Trades);
    await page.unroute("**/api/seconds/runs*", serveV3Runs);

    await page.getByLabel("Replay run").selectOption("");
    await page.waitForFunction(
      () => !new URLSearchParams(location.hash.slice(1)).has("run"),
    );

    // Newer `/runs` (v3, 4t · +6.0t, revB) while `/trades?meta=1` temporarily returns older
    // incompatible version A (revA): Explorer must reconcile BOTH endpoints once (no endless
    // `/runs` refresh loop!), expose Retry replay if they still disagree, and recover picker,
    // equity, and trade navigation on B once `/trades` serves B.
    let splitRunsCount = 0;
    let splitMetaCount = 0;
    let serveMetaB = false;
    const serveSplitRuns = async (route) => {
      splitRunsCount += 1;
      await serveV3Runs(route);
    };
    const serveSplitTrades = async (route) => {
      const url = new URL(route.request().url());
      if (url.searchParams.get("meta") === "1") splitMetaCount += 1;
      if (!serveMetaB) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            run_id: replayRunId,
            version: "older-incompatible-a",
            product: "GC",
            condition: "rsi_low_class_15 = 1",
            run_start: "2021-11-22",
            run_end: "2021-11-22",
            start: null,
            end: null,
            side: 1,
            horizon_seconds: 10,
            pins: { GC: revA },
            total_trades: 2,
            truncated: false,
            trades: [],
            equity_t: [day1Start + 20, day1Start + 40],
            equity_net_ticks: [3.5, 1.0],
            trade_entry_t: [day1Start + 10, day1Start + 30],
            trade_exit_t: [day1Start + 20, day1Start + 40],
            trade_symbols: ["GCZ1", "GCZ1"],
          }),
        });
        return;
      }
      await serveV3Trades(route);
    };
    await page.route("**/api/seconds/runs*", serveSplitRuns);
    await page.route("**/api/seconds/trades*", serveSplitTrades);
    await page.getByLabel("Replay run").selectOption(replayRunId);
    await retryBtn.waitFor();
    await page.waitForTimeout(250);
    if (splitRunsCount > 2 || splitMetaCount > 2) {
      failures.push(
        `catalog-newer mismatch looped endlessly (runs=${splitRunsCount}, meta=${splitMetaCount})`,
      );
    }
    // Now let `/trades` catch up to v3 (B) and click Retry replay -> full recovery on B!
    serveMetaB = true;
    await page.evaluate(() => {
      window.__vlineTexts = [];
    });
    const recoveredBWindow = page.waitForResponse(
      (r) =>
        r.url().includes("/api/seconds/trades") &&
        r.url().includes("meta=0") &&
        r.status() === 200,
    );
    await retryBtn.click();
    await recoveredBWindow;
    await nextTradeBtn.waitFor();
    await page.waitForTimeout(150);
    const bEquityDrawn = await page.evaluate(() =>
      window.__vlineTexts.some((e) =>
        e.text.includes("Replay Equity (net ticks)"),
      ),
    );
    if (!bEquityDrawn) {
      failures.push(
        "Replay Equity did not recover on B after catalog-newer reconciliation",
      );
    }
    await page.unroute("**/api/seconds/runs*", serveSplitRuns);
    await page.unroute("**/api/seconds/trades*", serveSplitTrades);

    await page.getByLabel("Replay run").selectOption("");
    await page.waitForFunction(
      () => !new URLSearchParams(location.hash.slice(1)).has("run"),
    );

    // Same-pin A/B catalog reconciliation: hold `/runs` pending while `/trades?meta=1` and
    // `meta=0` immediately resolve with compatible same-pin version A, fail `/runs` once, then
    // return same-pin version B on `/runs` while trades still serve A. Controls & equity must
    // stay hidden throughout pending, failed, and disagreeing states, and reopen ONLY after
    // manual Retry replay succeeds with all three responses agreeing on B.
    const samePinA = "same-pin-version-a";
    const samePinB = "same-pin-version-b";
    let runsMode = "hold_then_fail";
    let tradesMode = "same_a";
    let releaseHeldRuns;
    let sawHeldRuns;
    const heldRunsSeen = new Promise((resolve) => {
      sawHeldRuns = resolve;
    });
    let samePinRunsCount = 0;
    let samePinMetaCount = 0;
    const serveSamePinRuns = async (route) => {
      samePinRunsCount += 1;
      if (runsMode === "hold_then_fail") {
        sawHeldRuns();
        await new Promise((resolve) => {
          releaseHeldRuns = resolve;
        });
        await route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({ error: "Catalog temporarily unavailable" }),
        });
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          product: "GC",
          runs: [
            {
              id: replayRunId,
              version: samePinB,
              product: "GC",
              condition: "rsi_low_class_15 = 1",
              start: "2021-11-22",
              end: "2021-11-22",
              horizon_seconds: 10,
              side: 1,
              trades: 3,
              total_trades: 3,
              net_ticks: 4.5,
              gross_ticks: 6.0,
              win_rate: 2 / 3,
              exit_reasons: { target: 2, stop: 1, time: 0 },
              stop_vol: 1.0,
              target_vol: 2.0,
              pins: { GC: revB },
            },
          ],
        }),
      });
    };
    const serveSamePinTrades = async (route) => {
      const url = new URL(route.request().url());
      const isMeta = url.searchParams.get("meta") === "1";
      if (isMeta) samePinMetaCount += 1;
      const ver = tradesMode === "same_a" ? samePinA : samePinB;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          run_id: replayRunId,
          version: ver,
          product: "GC",
          condition: "rsi_low_class_15 = 1",
          run_start: "2021-11-22",
          run_end: "2021-11-22",
          start: isMeta ? null : day1Start,
          end: isMeta ? null : day1Start + 60,
          side: 1,
          horizon_seconds: 10,
          pins: { GC: revB },
          total_trades: 3,
          truncated: false,
          trades: isMeta ? [] : replacedTradeList,
          equity_t: isMeta
            ? [day1Start + 20, day1Start + 40, day1Start + 55]
            : [],
          equity_net_ticks: isMeta ? [3.5, 1.0, 4.5] : [],
          trade_entry_t: isMeta
            ? [day1Start + 10, day1Start + 30, day1Start + 45]
            : [],
          trade_exit_t: isMeta
            ? [day1Start + 20, day1Start + 40, day1Start + 55]
            : [],
          trade_symbols: isMeta ? ["GCZ1", "GCZ1", "GCZ1"] : [],
        }),
      });
    };
    expectCompareError = true;
    await page.route("**/api/seconds/runs*", serveSamePinRuns);
    await page.route("**/api/seconds/trades*", serveSamePinTrades);
    await page.evaluate(() => {
      window.__vlineTexts = [];
    });
    // Select run: currently cached `/runs` has replacedV3 !== samePinA -> triggers 1 sync,
    // which holds the new `/runs` pending while new `meta=1` & `meta=0` resolve with samePinA!
    await page.getByLabel("Replay run").selectOption(replayRunId);
    await heldRunsSeen;
    await page.waitForTimeout(150);
    if ((await nextTradeBtn.count()) !== 0) {
      failures.push(
        "Trade step buttons reopened while `/runs` reconciliation was still pending",
      );
    }
    const pendingRunsEquity = await page.evaluate(() =>
      window.__vlineTexts.some((e) =>
        e.text.includes("Replay Equity (net ticks)"),
      ),
    );
    if (pendingRunsEquity) {
      failures.push(
        "Replay Equity reopened while `/runs` reconciliation was still pending",
      );
    }
    // Fail `/runs` with HTTP 500: controls & equity must stay hidden and Retry replay must show.
    await page.evaluate(() => {
      window.__vlineTexts = [];
    });
    releaseHeldRuns?.();
    await page.getByText(/Catalog temporarily unavailable/).waitFor();
    await retryBtn.waitFor();
    await page.waitForTimeout(150);
    if ((await nextTradeBtn.count()) !== 0) {
      failures.push("Trade step buttons reopened after `/runs` failed");
    }
    const failedRunsEquity = await page.evaluate(() =>
      window.__vlineTexts.some((e) =>
        e.text.includes("Replay Equity (net ticks)"),
      ),
    );
    if (failedRunsEquity) {
      failures.push("Replay Equity reopened after `/runs` failed");
    }
    // Now serve same-pin B on `/runs` while trades still serve same-pin A -> must reconcile
    // once (bounded), stall with Retry replay, and keep controls/equity hidden.
    expectCompareError = false;
    runsMode = "same_b";
    samePinRunsCount = 0;
    samePinMetaCount = 0;
    await page.evaluate(() => {
      window.__vlineTexts = [];
    });
    await retryBtn.click();
    await page
      .getByText("Replay catalog and ledger versions disagree")
      .waitFor();
    await retryBtn.waitFor();
    await page.waitForTimeout(200);
    if (samePinRunsCount > 2 || samePinMetaCount > 2) {
      failures.push(
        `same-pin A/B reconciliation looped endlessly (runs=${samePinRunsCount}, meta=${samePinMetaCount})`,
      );
    }
    if ((await nextTradeBtn.count()) !== 0) {
      failures.push(
        "Trade step buttons reopened while same-pin catalog/ledger versions disagreed",
      );
    }
    // Finally let trades also serve same-pin B and click Retry replay -> all 3 agree, reopens!
    tradesMode = "same_b";
    await page.evaluate(() => {
      window.__vlineTexts = [];
    });
    const agreedWindowResp = page.waitForResponse(
      (r) =>
        r.url().includes("/api/seconds/trades") &&
        r.url().includes("meta=0") &&
        r.status() === 200,
    );
    await retryBtn.click();
    await agreedWindowResp;
    await nextTradeBtn.waitFor();
    await page.waitForTimeout(150);
    const agreedEquityDrawn = await page.evaluate(() =>
      window.__vlineTexts.some((e) =>
        e.text.includes("Replay Equity (net ticks)"),
      ),
    );
    if (!agreedEquityDrawn) {
      failures.push(
        "Replay Equity did not reopen once `/runs`, `meta=1`, and `meta=0` agreed on same-pin B",
      );
    }
    await page.unroute("**/api/seconds/runs*", serveSamePinRuns);
    await page.unroute("**/api/seconds/trades*", serveSamePinTrades);

    // Snapshot & Pattern Casebook links must preserve BOTH `pv=15` and `run=<id>` and reopen cleanly.
    await page.getByLabel("Replay run").selectOption("");
    await page.waitForFunction(
      () => !new URLSearchParams(location.hash.slice(1)).has("run"),
    );
    await page.getByLabel("Pivot overlay").selectOption("15");
    await page.getByLabel("Replay run").selectOption(replayRunId);
    await nextTradeBtn.waitFor();
    await page.waitForFunction((rid) => {
      const h = new URLSearchParams(location.hash.slice(1));
      return h.get("pv") === "15" && h.get("run") === rid;
    }, replayRunId);

    // 1) Snapshot drawer URL must carry `pv=15` and `run=<replayRunId>`.
    await page.getByRole("button", { name: "Snapshot" }).click();
    const snapBuildBtn = page.getByRole("button", {
      name: "Build & Copy Markdown",
    });
    await snapBuildBtn.waitFor();
    await snapBuildBtn.click();
    const snapPreview = page.getByLabel("Snapshot Markdown preview");
    await snapPreview.waitFor();
    const snapMd = await snapPreview.inputValue();
    const snapUrlMatch = snapMd.match(/\*\*Explorer URL:\*\*\s*(\S+)/);
    if (!snapUrlMatch) {
      failures.push("Snapshot Markdown missing Explorer URL");
    } else {
      const snapHash = new URLSearchParams(snapUrlMatch[1].split("#")[1] || "");
      if (snapHash.get("pv") !== "15" || snapHash.get("run") !== replayRunId) {
        failures.push(`Snapshot URL lost overlays: ${snapUrlMatch[1]}`);
      }
    }
    await page
      .locator(".ai-drawer")
      .getByRole("button", { name: "Close" })
      .click();

    // 2) Tags / Pattern Casebook save must persist `pv=15` and `run=<replayRunId>` and restore them on jump.
    await page.getByRole("button", { name: /^Tags \(/ }).click();
    await page.getByLabel("Pattern tag").fill("overlay_roundtrip");
    await page.getByLabel("Pattern note").fill("Both overlays active");
    const saveOverlayAnnResp = page.waitForResponse(
      (r) =>
        r.url().includes("/api/seconds/annotations") &&
        r.request().method() === "POST" &&
        r.status() === 200,
    );
    await page
      .getByRole("button", { name: /Tag (pinned second|view end)/ })
      .click();
    const savedOverlayAnn = await saveOverlayAnnResp.then((r) => r.json());
    const annHash = new URLSearchParams(
      (savedOverlayAnn.explorer_url || "").split("#")[1] || "",
    );
    if (annHash.get("pv") !== "15" || annHash.get("run") !== replayRunId) {
      failures.push(
        `Saved annotation explorer_url lost overlays: ${savedOverlayAnn.explorer_url}`,
      );
    }
    await page
      .locator(".ai-drawer")
      .getByRole("button", { name: "Close" })
      .click();

    // Turn both overlays off, then reopen via the saved Tag jump and verify both restore.
    await page.getByLabel("Pivot overlay").selectOption("0");
    await page.getByLabel("Replay run").selectOption("");
    await page.waitForFunction(() => {
      const h = new URLSearchParams(location.hash.slice(1));
      return !h.has("pv") && !h.has("run");
    });
    await page.getByRole("button", { name: /^Tags \(/ }).click();
    await page
      .locator(".ai-ann-jump", { hasText: "Both overlays active" })
      .click();
    await page.waitForFunction((rid) => {
      const h = new URLSearchParams(location.hash.slice(1));
      return h.get("pv") === "15" && h.get("run") === rid;
    }, replayRunId);
    await nextTradeBtn.waitFor();
    const restoredPv = await page.getByLabel("Pivot overlay").inputValue();
    const restoredRun = await page.getByLabel("Replay run").inputValue();
    if (restoredPv !== "15" || restoredRun !== replayRunId) {
      failures.push(
        `Tag jump did not restore overlay controls (pv=${restoredPv}, run=${restoredRun})`,
      );
    }
    await page
      .locator(".ai-drawer")
      .getByRole("button", { name: "Close" })
      .click();

    // 3) Reopen directly from the generated Snapshot URL and verify both overlays restore.
    if (snapUrlMatch) {
      await page.goto("about:blank");
      await page.goto(snapUrlMatch[1], { waitUntil: "domcontentloaded" });
      await nextTradeBtn.waitFor();
      const snapPv = await page.getByLabel("Pivot overlay").inputValue();
      const snapRun = await page.getByLabel("Replay run").inputValue();
      if (snapPv !== "15" || snapRun !== replayRunId) {
        failures.push(
          `Snapshot URL navigation did not restore overlays (pv=${snapPv}, run=${snapRun})`,
        );
      }
    }

    // 4) Forward Trade ▶ jump during a pending wheel-settle timer + delayed window fetch +
    //    mid-animation chart resize: the destination trade pin (+10) must survive animation
    //    settle and a second Trade ▶ step must advance to Trade 2 (+30).
    await page.goto("about:blank");
    await page.goto(
      `${base}/signals/#${new URLSearchParams({
        p: "GC",
        a: String(day1Start),
        b: String(day1Start + 9),
        c: "rsi_15",
        run: replayRunId,
        pins: JSON.stringify({ GC: revB }),
      })}`,
      { waitUntil: "domcontentloaded" },
    );
    await nextTradeBtn.waitFor();
    let holdJumpWindow = true;
    let releaseJumpWindow;
    const delayTradeJump = async (route) => {
      if (holdJumpWindow && route.request().url().includes("meta=0")) {
        holdJumpWindow = false;
        await new Promise((resolve) => {
          releaseJumpWindow = resolve;
        });
      }
      await route.continue();
    };
    await page.route("**/api/seconds/trades*", delayTradeJump);
    const jumpPlotBox = await page.locator(".plot").boundingBox();
    if (jumpPlotBox) {
      // Trigger a pending 140ms wheel-settle timer immediately before clicking Trade ▶.
      await page.mouse.move(
        jumpPlotBox.x + jumpPlotBox.width * 0.4,
        jumpPlotBox.y + jumpPlotBox.height * 0.3,
      );
      await page.mouse.wheel(0, 120);
    }
    await nextTradeBtn.click();
    // Resize the chart mid-animation (~60ms into the 220ms transition) while window fetch is held.
    await page.waitForTimeout(60);
    await page.setViewportSize({ width: 1340, height: 840 });
    await page.waitForTimeout(100);
    releaseJumpWindow?.();
    await page.unroute("**/api/seconds/trades*", delayTradeJump);
    await nextTradeBtn.waitFor();
    await page.waitForTimeout(220);
    const jump1At = await page.evaluate(() =>
      Number(new URLSearchParams(location.hash.slice(1)).get("at")),
    );
    if (jump1At !== day1Start + 10) {
      failures.push(
        `mid-animation resize or pending wheel timer cleared Trade 1 pin (at=${jump1At}, expected ${day1Start + 10})`,
      );
    }
    await page.locator(".decision-readout").getByText("14:00:10").waitFor();
    // Second Trade ▶ must advance to Trade 2 (+30), not re-select Trade 1.
    await nextTradeBtn.click();
    await page.getByText(/Trade 2 of 2 · GCZ1/).waitFor();
    await page.waitForTimeout(280);
    const jump2At = await page.evaluate(() =>
      Number(new URLSearchParams(location.hash.slice(1)).get("at")),
    );
    if (jump2At !== day1Start + 30) {
      failures.push(
        `second Trade ▶ after resize did not advance to Trade 2 (at=${jump2At}, expected ${day1Start + 30})`,
      );
    }
    await page.setViewportSize({ width: 1400, height: 900 });

    await page.getByLabel("Pivot overlay").selectOption("0");
    await page.getByLabel("Replay run").selectOption("");
    await page.waitForFunction(() => {
      const h = new URLSearchParams(location.hash.slice(1));
      return !h.has("pv") && !h.has("run");
    });
  }

  // 5) Fast pivot sensitivity (`pvs=`) and raw Derived Pivots (`dpv=rsi_60`) in Chromium:
  //    Verify Speed selector visibility, real backend requests for sensitivity=0.5 & series=rsi_60,
  //    auto-selection of `rsi_60`, URL hash persistence, and causal provisional diamond rendering.
  await page.goto("about:blank");
  await page.goto(
    `${base}/signals/#${new URLSearchParams({
      p: "GC",
      a: String(day1Start + 10),
      b: String(day1Start + 50),
      c: "rsi_15",
      pins: JSON.stringify({ GC: revB }),
    })}`,
    { waitUntil: "domcontentloaded" },
  );
  await page.getByLabel("Pivot overlay").waitFor();
  if ((await page.getByLabel("Pivot sensitivity").count()) !== 0) {
    failures.push(
      "Pivot sensitivity selector should be hidden when both Pivots and Derived pivots are Off",
    );
  }
  const fastPriceResp = page.waitForResponse(
    (r) =>
      r.url().includes("/api/seconds/pivots") &&
      r.url().includes("series=price") &&
      r.url().includes("sensitivity=0.5") &&
      r.status() === 200,
  );
  await page.getByLabel("Pivot overlay").selectOption("15");
  await page.getByLabel("Pivot sensitivity").waitFor();
  await page.getByLabel("Pivot sensitivity").selectOption("0.5");
  const fastPriceData = await fastPriceResp.then((r) => r.json());
  if (
    fastPriceData.source !== "computed" ||
    fastPriceData.sensitivity !== 0.5
  ) {
    failures.push(
      `unexpected fast price pivots payload: ${JSON.stringify(fastPriceData)}`,
    );
  }
  await page.waitForFunction(() => {
    const h = new URLSearchParams(location.hash.slice(1));
    return h.get("pv") === "15" && h.get("pvs") === "0.5";
  });

  // Select Derived Pivots: RSI 60 (raw) -> auto-adds rsi_60 to selected inputs & fetches series=rsi_60.
  const rsi60PivotResp = page.waitForResponse(
    (r) =>
      r.url().includes("/api/seconds/pivots") &&
      r.url().includes("series=rsi_60") &&
      r.url().includes("sensitivity=0.5") &&
      r.status() === 200,
  );
  await page.getByLabel("Derived pivots").selectOption("rsi_60");
  const rsi60PivotData = await rsi60PivotResp.then((r) => r.json());
  if (
    !rsi60PivotData.available ||
    rsi60PivotData.series !== "rsi_60" ||
    rsi60PivotData.source !== "computed"
  ) {
    failures.push(
      `unexpected raw rsi_60 pivots payload: ${JSON.stringify(rsi60PivotData)}`,
    );
  }
  await page.waitForFunction(() => {
    const h = new URLSearchParams(location.hash.slice(1));
    const cols = (h.get("c") || "").split(",");
    return (
      h.get("dpv") === "rsi_60" &&
      h.get("pvs") === "0.5" &&
      cols.includes("rsi_60")
    );
  });

  // Verify canvas rendering of raw rsi_60 confirmed pivots, provisional `~H 72%` diamond,
  // `rsi_60_pivots` trend strip, and strict causal hiding of provisional when right edge < extreme_t.
  const provPage = await browser.newPage({
    viewport: { width: 1400, height: 900 },
  });
  provPage.on("pageerror", (error) =>
    failures.push(`provPage error: ${error.message}`),
  );
  provPage.on("console", (message) => {
    if (message.type() === "error")
      failures.push(`provPage console: ${message.text()}`);
  });
  await provPage.addInitScript(() => {
    window.__provTexts = [];
    window.__provRectColors = [];
    const origFill = CanvasRenderingContext2D.prototype.fillText;
    CanvasRenderingContext2D.prototype.fillText = function (
      text,
      x,
      y,
      ...rest
    ) {
      window.__provTexts.push(String(text));
      return origFill.call(this, text, x, y, ...rest);
    };
    const origRect = CanvasRenderingContext2D.prototype.fillRect;
    CanvasRenderingContext2D.prototype.fillRect = function (x, y, w, h) {
      if (typeof this.fillStyle === "string" && w > 0 && h > 0) {
        window.__provRectColors.push(this.fillStyle.toLowerCase());
      }
      return origRect.call(this, x, y, w, h);
    };
  });
  try {
    let forceStaleProvisional = false;
    await provPage.route("**/api/seconds/pivots*", async (route) => {
      const url = new URL(route.request().url());
      if (url.searchParams.get("series") === "rsi_60") {
        const endT = Number(url.searchParams.get("end"));
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            product: "GC",
            frame: 15,
            series: "rsi_60",
            start: Number(url.searchParams.get("start")),
            end: endT,
            available: true,
            total: 1,
            truncated: false,
            sensitivity: 0.5,
            source: "computed",
            pins: { GC: revB },
            pivots:
              endT >= day1Start + 32
                ? [
                    {
                      side: "low",
                      day: "2021-11-22",
                      symbol: "GCZ1",
                      extreme_t: day1Start + 22,
                      confirmed_t: day1Start + 32,
                      level: 36.0,
                      threshold: 3.5,
                      classification: 1,
                    },
                  ]
                : [],
            provisional:
              forceStaleProvisional || endT >= day1Start + 44
                ? {
                    side: "high",
                    day: "2021-11-22",
                    symbol: "GCZ1",
                    extreme_t: day1Start + 38,
                    asof_t: day1Start + 44,
                    level: 58.0,
                    threshold: 3.5,
                    progress: 0.72,
                    current_value: 55.48,
                    reversal_remaining: 0.98,
                  }
                : null,
            trend: {
              t: [day1Start + 10, day1Start + 44],
              v: [0, 1],
            },
          }),
        });
        return;
      }
      await route.continue();
    });
    await provPage.goto(
      `${base}/signals/#${new URLSearchParams({
        p: "GC",
        a: String(day1Start + 10),
        b: String(day1Start + 50),
        s: "15",
        c: "rsi_60",
        pvs: "0.5",
        dpv: "rsi_60",
        pins: JSON.stringify({ GC: revB }),
      })}`,
      { waitUntil: "domcontentloaded" },
    );
    await provPage.waitForFunction(() => {
      const texts = window.__provTexts || [];
      const colors = window.__provRectColors || [];
      return (
        texts.includes("HL") &&
        texts.includes("~H 72%") &&
        texts.includes("rsi_60_pivots") &&
        colors.includes("#53b896")
      );
    });
    // Live backward drag on the SAME mounted chart with 15s display step to a cutoff strictly
    // AFTER extreme_t (+38) and strictly BEFORE asof_t / trend flip (+44) inside the partially
    // visible [+30, +45] bucket, while keeping the stale asof_t=+44 response active: neither the
    // diamond marker, legend, nor the partially visible [+30, +45] derived trend strip bucket
    // may disclose future state (`~H 72%` or bullish green `#53b896`) mid-drag or after settle.
    forceStaleProvisional = true;
    const provCanvas = provPage.locator(".plot canvas").last();
    const provBox = await provCanvas.boundingBox();
    if (!provBox) {
      failures.push("provPage canvas boundingBox missing");
    } else {
      const plotW = provBox.width - 64;
      const midY = provBox.y + provBox.height * 0.5;
      // Current span is 40s ([+10, +50]); dragging right by 22% shifts view back ~9s to [+1, +41],
      // which lies strictly between +40 (final 10s bucket start) and +44 (provisional asof_t & trend flip).
      await provPage.mouse.move(provBox.x + plotW * 0.4, midY);
      await provPage.mouse.down();
      await provPage.mouse.move(provBox.x + plotW * 0.62, midY, { steps: 4 });
      await provPage.evaluate(() => {
        window.__provTexts = [];
        window.__provRectColors = [];
      });
      await provPage.mouse.move(provBox.x + plotW * 0.63, midY, { steps: 1 });
      await provPage.waitForTimeout(50);
      const midDragTexts = await provPage.evaluate(() => [
        ...window.__provTexts,
      ]);
      const midDragColors = await provPage.evaluate(() => [
        ...window.__provRectColors,
      ]);
      if (midDragTexts.some((t) => t.includes("~H 72%"))) {
        failures.push(
          `live backward drag disclosed future provisional state (~H 72%) before settle: ${JSON.stringify(midDragTexts)}`,
        );
      }
      if (midDragColors.includes("#53b896")) {
        failures.push(
          `live backward drag disclosed future derived trend strip (#53b896) before settle: ${JSON.stringify(midDragColors)}`,
        );
      }
      await provPage.evaluate(() => {
        window.__provTexts = [];
        window.__provRectColors = [];
      });
      await provPage.mouse.up();
      await provPage.waitForTimeout(260);
      const settledB = await provPage.evaluate(() =>
        Number(new URLSearchParams(location.hash.slice(1)).get("b")),
      );
      const settledTexts = await provPage.evaluate(() => [
        ...window.__provTexts,
      ]);
      const settledColors = await provPage.evaluate(() => [
        ...window.__provRectColors,
      ]);
      if (
        !(settledB > day1Start + 38 && settledB < day1Start + 44) ||
        settledTexts.some((t) => t.includes("~H 72%")) ||
        settledColors.includes("#53b896")
      ) {
        failures.push(
          `settled backward drag leaked stale provisional or strip color (b=${settledB}, target=(${day1Start + 38},${day1Start + 44}), texts=${JSON.stringify(settledTexts)}, green=${settledColors.includes("#53b896")})`,
        );
      }
    }
    forceStaleProvisional = false;
    // Navigate to an earlier cutoff (+35, before provisional extreme_t +38): `~H 72%` must vanish.
    await provPage.goto("about:blank");
    await provPage.evaluate(() => {
      window.__provTexts = [];
    });
    await provPage.goto(
      `${base}/signals/#${new URLSearchParams({
        p: "GC",
        a: String(day1Start + 10),
        b: String(day1Start + 35),
        c: "rsi_60",
        pvs: "0.5",
        dpv: "rsi_60",
        pins: JSON.stringify({ GC: revB }),
      })}`,
      { waitUntil: "domcontentloaded" },
    );
    await provPage.waitForFunction(() =>
      (window.__provTexts || []).includes("HL"),
    );
    await provPage.waitForTimeout(150);
    const earlyProvTexts = await provPage.evaluate(() => [
      ...window.__provTexts,
    ]);
    if (earlyProvTexts.includes("~H 72%")) {
      failures.push(
        `provisional marker leaked before extreme_t (+38) at cutoff +35 (${JSON.stringify(earlyProvTexts)})`,
      );
    }
  } finally {
    await provPage.close();
  }

  // Save and reopen a Casebook annotation with pv=15, pvs=0.5, dpv=rsi_60, and verify
  // lost-response retry idempotency vs. sensitivity change creating a distinct draft id.
  await page.getByRole("button", { name: /^Tags \(/ }).click();
  await page.getByLabel("Pattern tag").fill("fast_pivot_case");
  await page.getByLabel("Pattern note").fill("Fast 0.5x + raw rsi_60");
  const saveFastAnn = page.waitForResponse(
    (r) =>
      r.url().includes("/api/seconds/annotations") &&
      r.request().method() === "POST" &&
      r.status() === 200,
  );
  await page.getByRole("button", { name: "Tag view end" }).click();
  const savedFastAnn = await saveFastAnn.then((r) => r.json());
  if (
    savedFastAnn.pivots !== 15 ||
    savedFastAnn.pivot_sensitivity !== 0.5 ||
    savedFastAnn.derived_pivots !== "rsi_60" ||
    !savedFastAnn.explorer_url.includes("pvs=0.5") ||
    !savedFastAnn.explorer_url.includes("dpv=rsi_60")
  ) {
    failures.push(
      `saved fast-pivot annotation lost pvs/dpv: ${JSON.stringify(savedFastAnn)}`,
    );
  }
  await page
    .locator(".ai-drawer")
    .getByRole("button", { name: "Close" })
    .click();

  await page.getByLabel("Derived pivots").selectOption("");
  await page.getByLabel("Pivot overlay").selectOption("0");
  await page.waitForFunction(() => {
    const h = new URLSearchParams(location.hash.slice(1));
    return !h.has("pv") && !h.has("pvs") && !h.has("dpv");
  });

  // Reopen saved fast-pivot annotation from Tags -> must restore pv=15, pvs=0.5, dpv=rsi_60!
  await page.getByRole("button", { name: /^Tags \(/ }).click();
  await page
    .locator(".ai-ann-jump", { hasText: "Fast 0.5x + raw rsi_60" })
    .click();
  await page.waitForFunction(() => {
    const h = new URLSearchParams(location.hash.slice(1));
    return (
      h.get("pv") === "15" &&
      h.get("pvs") === "0.5" &&
      h.get("dpv") === "rsi_60"
    );
  });

  // Lost-response retry: abort first POST after server would have received it, verify unchanged
  // retry reuses same id, then change sensitivity to 0.25 and verify a distinct id is generated.
  await page.getByLabel("Pattern tag").fill("fast_pivot_case");
  await page.getByLabel("Pattern note").fill("Retry pvs check");
  const seenRetryIds = [];
  let failNextPost = true;
  const retryHandler = async (route) => {
    if (route.request().method() === "POST") {
      const body = JSON.parse(route.request().postData() || "{}");
      seenRetryIds.push({ id: body.id, pvs: body.pivot_sensitivity });
      if (failNextPost) {
        failNextPost = false;
        const resp = await route.fetch();
        await resp.text();
        await route.abort("failed");
        return;
      }
    }
    await route.continue();
  };
  await page.route("**/api/seconds/annotations*", retryHandler);
  expectCompareError = true;
  try {
    await page
      .getByRole("button", { name: /^Tag (view end|pinned second)$/ })
      .click();
    await page.waitForTimeout(150);
    // Retry unchanged draft -> must reuse exact same id and succeed idempotently.
    const retryOkResp = page.waitForResponse(
      (r) =>
        r.url().includes("/api/seconds/annotations") &&
        r.request().method() === "POST" &&
        r.status() === 200,
    );
    await page
      .getByRole("button", { name: /^Tag (view end|pinned second)$/ })
      .click();
    await retryOkResp;
    // Simulate another lost response, then change sensitivity to 0.25 -> must get a fresh id.
    await page.getByLabel("Pattern note").fill("Retry pvs changed");
    failNextPost = true;
    await page
      .getByRole("button", { name: /^Tag (view end|pinned second)$/ })
      .click();
    await page.waitForTimeout(150);
    await page.getByLabel("Pivot sensitivity").selectOption("0.25");
    const retryChangedResp = page.waitForResponse(
      (r) =>
        r.url().includes("/api/seconds/annotations") &&
        r.request().method() === "POST" &&
        r.status() === 200,
    );
    await page
      .getByRole("button", { name: /^Tag (view end|pinned second)$/ })
      .click();
    await retryChangedResp;
  } finally {
    expectCompareError = false;
    await page.unroute("**/api/seconds/annotations*", retryHandler);
  }
  if (
    seenRetryIds.length !== 4 ||
    seenRetryIds[0].id !== seenRetryIds[1].id ||
    seenRetryIds[2].id === seenRetryIds[3].id ||
    seenRetryIds[3].pvs !== 0.25
  ) {
    failures.push(
      `retry draft idempotency/sensitivity distinction failed: ${JSON.stringify(seenRetryIds)}`,
    );
  }
  // Clean up all temporary fast_pivot_case test annotations (including the persisted lost-response 0.5x one).
  for (const noteText of [
    "Fast 0.5x + raw rsi_60",
    "Retry pvs check",
    "Retry pvs changed",
    "Retry pvs changed",
  ]) {
    const delResp = page.waitForResponse(
      (r) =>
        r.url().includes("/api/seconds/annotations") &&
        r.request().method() === "DELETE" &&
        r.status() === 200,
    );
    await page
      .locator(".ai-ann-row", { hasText: noteText })
      .first()
      .locator(".ai-ann-del")
      .click();
    await delResp;
  }
  await page
    .locator(".ai-drawer")
    .getByRole("button", { name: "Close" })
    .click();

  // Unchecking the underlying `rsi_60` input while `dpv=rsi_60` is active must disable
  // `derivedPivots`, drop `dpv` from the URL hash, and save/reopen an annotation without
  // silently re-adding `rsi_60`.
  await page.getByLabel("Derived pivots").selectOption("rsi_60");
  await page.waitForFunction(() => {
    const h = new URLSearchParams(location.hash.slice(1));
    return (
      h.get("dpv") === "rsi_60" &&
      (h.get("c") || "").split(",").includes("rsi_60")
    );
  });
  await page
    .locator("#selected-inputs label", { hasText: /^rsi_60$/ })
    .locator('input[type="checkbox"]')
    .click();
  await page.waitForFunction(() => {
    const h = new URLSearchParams(location.hash.slice(1));
    return !h.has("dpv") && !(h.get("c") || "").split(",").includes("rsi_60");
  });
  const dpvAfterUncheck = await page.getByLabel("Derived pivots").inputValue();
  if (dpvAfterUncheck !== "") {
    failures.push(
      `unchecking rsi_60 did not disable Derived pivots (value=${dpvAfterUncheck})`,
    );
  }
  await page.getByRole("button", { name: /^Tags \(/ }).click();
  await page.getByLabel("Pattern tag").fill("fast_pivot_case");
  await page.getByLabel("Pattern note").fill("After unchecking rsi_60");
  const saveUncheckedAnn = page.waitForResponse(
    (r) =>
      r.url().includes("/api/seconds/annotations") &&
      r.request().method() === "POST" &&
      r.status() === 200,
  );
  await page
    .getByRole("button", { name: /^Tag (view end|pinned second)$/ })
    .click();
  const savedUnchecked = await saveUncheckedAnn.then((r) => r.json());
  if (
    savedUnchecked.derived_pivots ||
    savedUnchecked.columns.includes("rsi_60") ||
    savedUnchecked.explorer_url.includes("dpv=")
  ) {
    failures.push(
      `annotation after unchecking rsi_60 retained stale derived state: ${JSON.stringify(savedUnchecked)}`,
    );
  }
  await page
    .locator(".ai-ann-jump", { hasText: "After unchecking rsi_60" })
    .click();
  await page.waitForTimeout(150);
  const reopenedHash = await page.evaluate(() => {
    const h = new URLSearchParams(location.hash.slice(1));
    return { dpv: h.get("dpv"), cols: (h.get("c") || "").split(",") };
  });
  if (reopenedHash.dpv || reopenedHash.cols.includes("rsi_60")) {
    failures.push(
      `reopening unchecked annotation re-added rsi_60 or dpv: ${JSON.stringify(reopenedHash)}`,
    );
  }
  const delUnchecked = page.waitForResponse(
    (r) =>
      r.url().includes("/api/seconds/annotations") &&
      r.request().method() === "DELETE" &&
      r.status() === 200,
  );
  await page
    .locator(".ai-ann-row", { hasText: "After unchecking rsi_60" })
    .first()
    .locator(".ai-ann-del")
    .click();
  await delUnchecked;
  await page
    .locator(".ai-drawer")
    .getByRole("button", { name: "Close" })
    .click();

  // Selecting a derived pivot series at the 24-input limit must keep the previous selection
  // and explain the limit instead of enabling an inconsistent overlay without its pane.
  const limitPage = await browser.newPage({
    viewport: { width: 1400, height: 900 },
  });
  limitPage.on("pageerror", (error) =>
    failures.push(`limitPage error: ${error.message}`),
  );
  try {
    const synthNames = Array.from({ length: 24 }, (_, idx) => `f_${idx}`);
    await limitPage.route("**/api/seconds/timeline*", async (route) => {
      const resp = await route.fetch();
      const body = await resp.json();
      for (const name of synthNames) {
        body.features[name] = {
          description: `Synthetic ${name}`,
          readiness: "1m",
          unit: "index",
          discrete: false,
        };
      }
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(body),
      });
    });
    await limitPage.route("**/api/seconds/window*", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ blocks: [], pins: { GC: revB } }),
      });
    });
    await limitPage.goto(
      `${base}/signals/#${new URLSearchParams({
        p: "GC",
        a: String(day1Start + 10),
        b: String(day1Start + 50),
        c: synthNames.join(","),
        dpv: "rsi_60",
        pins: JSON.stringify({ GC: revB }),
      })}`,
      { waitUntil: "domcontentloaded" },
    );
    await limitPage.getByLabel("Derived pivots").waitFor();
    await limitPage.waitForFunction(() => {
      const h = new URLSearchParams(location.hash.slice(1));
      return !h.has("dpv");
    });
    const restoredLimitDpv = await limitPage
      .getByLabel("Derived pivots")
      .inputValue();
    if (restoredLimitDpv !== "") {
      failures.push(
        `URL restore with 24 inputs + distinct dpv did not clear Derived pivots (${restoredLimitDpv})`,
      );
    }
    await limitPage.getByLabel("Derived pivots").selectOption("rsi_60");
    await limitPage.waitForTimeout(100);
    const limitDpv = await limitPage.getByLabel("Derived pivots").inputValue();
    const limitFlash = await limitPage.locator(".control-flash").textContent();
    if (limitDpv !== "" || !(limitFlash || "").includes("24-input limit")) {
      failures.push(
        `24-input limit did not refuse derived pivot selection (dpv=${limitDpv}, flash=${limitFlash})`,
      );
    }
  } finally {
    await limitPage.close();
  }

  // Revision missing `rsi_60` (revA): URL restore with `dpv=rsi_60` must clear `dpv`, and
  // interactive selection of `RSI 60 (raw)` must keep Derived pivots off with an explanation.
  const missingFeatPage = await browser.newPage({
    viewport: { width: 1400, height: 900 },
  });
  missingFeatPage.on("pageerror", (error) =>
    failures.push(`missingFeatPage error: ${error.message}`),
  );
  try {
    await missingFeatPage.goto(
      `${base}/signals/#${new URLSearchParams({
        p: "GC",
        a: String(day1Start + 10),
        b: String(day1Start + 50),
        c: "rsi_15",
        dpv: "rsi_60",
        pins: JSON.stringify({ GC: revA }),
      })}`,
      { waitUntil: "domcontentloaded" },
    );
    await missingFeatPage.getByLabel("Derived pivots").waitFor();
    await missingFeatPage.waitForFunction(() => {
      const h = new URLSearchParams(location.hash.slice(1));
      return !h.has("dpv");
    });
    const restoredMissingDpv = await missingFeatPage
      .getByLabel("Derived pivots")
      .inputValue();
    if (restoredMissingDpv !== "") {
      failures.push(
        `missing-feature URL restore kept dpv=${restoredMissingDpv}`,
      );
    }
    await missingFeatPage.getByLabel("Derived pivots").selectOption("rsi_60");
    await missingFeatPage.waitForTimeout(100);
    const interactiveMissingDpv = await missingFeatPage
      .getByLabel("Derived pivots")
      .inputValue();
    const missingFlash = await missingFeatPage
      .locator(".control-flash")
      .textContent();
    if (
      interactiveMissingDpv !== "" ||
      !(missingFlash || "").includes("unavailable")
    ) {
      failures.push(
        `missing-feature interactive selection did not refuse rsi_60 (dpv=${interactiveMissingDpv}, flash=${missingFlash})`,
      );
    }
  } finally {
    await missingFeatPage.close();
  }

  await page.getByLabel("Derived pivots").selectOption("");
  await page.getByLabel("Pivot overlay").selectOption("0");
  await page.waitForFunction(() => {
    const h = new URLSearchParams(location.hash.slice(1));
    return !h.has("pv") && !h.has("pvs") && !h.has("dpv");
  });

  // Verify UX polish:
  // 1) Bare /signals/ (no hash) opens on the latest active session (clamped to that session and
  //    capped at 7200 trading seconds), skipping leading and trailing post_roll exclusions.
  // 2) Same-tab hashchange (e.g., pasting a deep link into an open tab) immediately updates
  //    rendered UI controls and pinned readout without reloading the page.
  // 3) The Pinned × readout chip stays single-line under the full loaded readout heading.
  const uxPage = await browser.newPage({
    viewport: { width: 1280, height: 800 },
  });
  try {
    const day2Start = day1Start + 86400;
    await uxPage.goto(`${base}/signals/`, { waitUntil: "domcontentloaded" });
    await uxPage.getByLabel("Pivot overlay").waitFor();
    await uxPage.waitForFunction(() => {
      const h = new URLSearchParams(location.hash.slice(1));
      return Boolean(h.get("a") && h.get("b"));
    });
    const bareBounds = await uxPage.evaluate(() => {
      const h = new URLSearchParams(location.hash.slice(1));
      return { a: Number(h.get("a")), b: Number(h.get("b")) };
    });
    if (bareBounds.a !== day2Start || bareBounds.b !== day2Start + 60) {
      failures.push(
        `bare /signals/ expected latest active session [${day2Start}, ${day2Start + 60}], got [${bareBounds.a}, ${bareBounds.b}]`,
      );
    }

    await uxPage.evaluate(() => {
      window.__uxNoReloadSentinel = "kept";
    });
    const targetHash = new URLSearchParams({
      p: "GC",
      a: String(day1Start + 10),
      b: String(day1Start + 50),
      c: "rsi_60,rsi_15",
      at: String(day1Start + 30),
      pv: "15",
      pvs: "0.35",
      dpv: "rsi_60",
      pins: JSON.stringify({ GC: revB }),
    }).toString();
    await uxPage.evaluate((h) => {
      window.location.hash = "#" + h;
    }, targetHash);
    const chipBtn = uxPage
      .locator(".decision-readout")
      .getByRole("button", { name: /Pinned/ });
    await chipBtn.waitFor();
    await uxPage.waitForFunction(() => {
      const head = document.querySelector(
        ".decision-readout .readout-head strong",
      );
      return Boolean(
        head && head.textContent && head.textContent.includes("·"),
      );
    });
    const navCheck = await uxPage.evaluate(() => {
      const h = new URLSearchParams(location.hash.slice(1));
      return {
        sentinel: window.__uxNoReloadSentinel,
        a: Number(h.get("a")),
        b: Number(h.get("b")),
        at: Number(h.get("at")),
        pv: h.get("pv"),
        pvs: h.get("pvs"),
        dpv: h.get("dpv"),
      };
    });
    const uiPv = await uxPage.getByLabel("Pivot overlay").inputValue();
    const uiPvs = await uxPage.getByLabel("Pivot sensitivity").inputValue();
    const uiDpv = await uxPage.getByLabel("Derived pivots").inputValue();
    if (
      navCheck.sentinel !== "kept" ||
      navCheck.a !== day1Start + 10 ||
      navCheck.b !== day1Start + 50 ||
      navCheck.at !== day1Start + 30 ||
      uiPv !== "15" ||
      uiPvs !== "0.35" ||
      uiDpv !== "rsi_60"
    ) {
      failures.push(
        `same-tab hashchange did not restore explorer state without reload (${JSON.stringify({ navCheck, uiPv, uiPvs, uiDpv })})`,
      );
    }
    const chipStyle = await chipBtn.evaluate((el) => {
      const cs = getComputedStyle(el);
      const rect = el.getBoundingClientRect();
      const range = document.createRange();
      range.selectNodeContents(el);
      return {
        whiteSpace: cs.whiteSpace,
        height: rect.height,
        lineCount: range.getClientRects().length,
      };
    });
    if (
      chipStyle.whiteSpace !== "nowrap" ||
      chipStyle.lineCount !== 1 ||
      chipStyle.height > 32
    ) {
      failures.push(
        `Pinned chip wrapped or lost nowrap (${JSON.stringify(chipStyle)})`,
      );
    }

    // Verify exclusion skipping (leading and trailing post_roll) and 7200 trading-second cap
    // across a multi-segment active session.
    const synthLongActiveEnd = day2Start + 11000;
    const synthExpectedStart = day2Start + 2800; // 5000s seg2 + 2200s seg1 = 7200 trading seconds
    const injectRollAndLongActive = async (route) => {
      const resp = await route.fetch();
      const json = await resp.json();
      json.sessions = [
        {
          day: "2021-11-21",
          symbol: "GCZ1",
          previous: "GCQ1",
          pending: null,
          status: "post_roll",
          segments: [[day1Start - 86400, day1Start - 86400 + 900]],
        },
        {
          day: "2021-11-22",
          symbol: "GCZ1",
          previous: null,
          pending: null,
          status: "active",
          segments: [[day1Start, day1Start + 60]],
        },
        {
          day: "2021-11-23",
          symbol: "GCZ1",
          previous: null,
          pending: null,
          status: "active",
          segments: [
            [day2Start, day2Start + 5000],
            [day2Start + 6000, synthLongActiveEnd],
          ],
        },
        {
          day: "2021-11-24",
          symbol: "GCG2",
          previous: "GCZ1",
          pending: null,
          status: "post_roll",
          segments: [[day2Start + 86400, day2Start + 86400 + 900]],
        },
      ];
      await route.fulfill({ response: resp, json });
    };
    await uxPage.route("**/api/seconds/timeline*", injectRollAndLongActive);
    try {
      await uxPage.goto("about:blank");
      await uxPage.goto(`${base}/signals/`, { waitUntil: "domcontentloaded" });
      await uxPage.getByLabel("Pivot overlay").waitFor();
      await uxPage.waitForFunction(() => {
        const h = new URLSearchParams(location.hash.slice(1));
        return Boolean(h.get("a") && h.get("b"));
      });
      const synthBounds = await uxPage.evaluate(() => {
        const h = new URLSearchParams(location.hash.slice(1));
        return { a: Number(h.get("a")), b: Number(h.get("b")) };
      });
      if (
        synthBounds.a !== synthExpectedStart ||
        synthBounds.b !== synthLongActiveEnd
      ) {
        failures.push(
          `bare /signals/ with post_roll and >7200s active session expected [${synthExpectedStart}, ${synthLongActiveEnd}], got [${synthBounds.a}, ${synthBounds.b}]`,
        );
      }
    } finally {
      await uxPage.unroute("**/api/seconds/timeline*", injectRollAndLongActive);
    }
  } finally {
    await uxPage.close();
  }

  // Hindsight labels pin the exact decision second even in a coarse display bucket.
  const moves = await browser.newPage();
  try {
    const id = "e".repeat(64);
    await moves.route("**/api/seconds/opportunities?*", (route) => {
      const end = Number(
        new URL(route.request().url()).searchParams.get("end"),
      );
      return route.fulfill({
        json: {
          run: id,
          runs: [
            {
              id,
              first: "2021-01-04",
              last: "2021-01-04",
              spec: {
                horizon: 300,
                reach: 120,
                target_vol: 1.5,
                min_ticks: 4,
                adverse: 0.25,
                retain: 0.5,
              },
            },
          ],
          markers: [21, 22, 45]
            .map((offset, i) => ({
              t: day1Start + offset,
              held: i === 0,
              side: i === 0 ? 1 : -1,
              reach: 7,
              target: 4,
              adverse: 1,
              peak: 6,
              retained: i === 0 ? 0.8 : -0.2,
              change: i === 0 ? 5 : 1,
            }))
            .filter((marker) => marker.t <= end),
        },
      });
    });
    await moves.goto(
      `${base}/signals/#p=GC&a=${day1Start + 10}&b=${day1Start + 50}&s=60`,
    );
    const toggle = moves.getByRole("checkbox", { name: "Opportunities" });
    await toggle.check();
    const next = moves.getByRole("button", {
      name: "Next visible opportunity",
    });
    await next.click();
    await moves
      .locator(".opportunity-detail")
      .filter({ hasText: "Up · Held" })
      .waitFor();
    await next.click();
    await moves
      .locator(".opportunity-detail")
      .filter({ hasText: "Down · Crossed the starting price" })
      .waitFor();
    await moves.waitForFunction(
      ([run, at]) => {
        const hash = new URLSearchParams(location.hash.slice(1));
        return hash.get("opps") === run && Number(hash.get("at")) === at;
      },
      [id, day1Start + 22],
    );

    const plot = await moves.locator(".plot").boundingBox();
    if (!plot) throw new Error("Opportunity plot unavailable");
    const plotWidth = plot.width - 64;
    const priceY = plot.y + 40;
    await moves.mouse.move(plot.x + plotWidth * (11 / 40), priceY);
    await moves
      .locator(".opportunity-detail")
      .filter({ hasText: "Up · Held" })
      .waitFor();

    // A price bucket can extend beyond the last completed decision in view.
    const clippedMoves = moves.waitForResponse((response) => {
      const url = new URL(response.url());
      return (
        url.pathname === "/api/seconds/opportunities" &&
        Number(url.searchParams.get("end")) === day1Start + 44
      );
    });
    await moves.keyboard.down("Shift");
    await moves.mouse.move(plot.x + 1, priceY);
    await moves.mouse.down();
    await moves.mouse.move(plot.x + plotWidth * (34.6 / 40), priceY, {
      steps: 3,
    });
    await moves.mouse.up();
    await moves.keyboard.up("Shift");
    await clippedMoves;
    await moves.getByText("│ 1 crossed start", { exact: true }).waitFor();
    await toggle.uncheck();
    await moves.locator(".opportunity-bar").waitFor({ state: "detached" });
  } finally {
    await moves.close();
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
