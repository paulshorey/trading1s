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
// Probe and launch the same browser: the full Chromium, not the headless shell.
const browser = await chromium.launch({
  executablePath: chromium.executablePath(),
});
const failures = [];
let aborting = false; // the lost-answer check aborts one response on purpose
try {
  const page = await browser.newPage({
    viewport: { width: 1400, height: 900 },
  });
  page.on("pageerror", (error) =>
    failures.push(`page error: ${error.message}`),
  );
  page.on("console", (message) => {
    if (aborting && /net::ERR_FAILED|status of (409|500)/.test(message.text()))
      return;
    if (message.type() === "error") failures.push(`console: ${message.text()}`);
  });
  const shaded = page.waitForResponse(
    (r) => r.url().includes("/api/panel/window") && r.url().includes("where="),
  );
  // Start with an outcome label chosen: shading must withhold it.
  await page.goto(`${base}/panel/?archive=1#p=ES&c=mom_60&o=fwd_60`);
  await page.getByRole("button", { name: "Find where" }).click();
  const sheet = page.getByRole("complementary", { name: "Find where" });
  await sheet.getByLabel("Input of clause 1").selectOption("mom_60");
  await sheet.getByLabel("Operator of clause 1").selectOption("<");
  await sheet.getByLabel("Value of clause 1").fill("0");
  await sheet.getByRole("button", { name: "Shade" }).click();
  const shadedResponse = await shaded;
  if (new URL(shadedResponse.url()).searchParams.get("labels"))
    failures.push(
      `a shaded window asked for outcomes: ${shadedResponse.url()}`,
    );
  const window = await shadedResponse.json();
  if (!window.match?.some((v) => v > 0))
    failures.push("the window came back without matched buckets");
  if (window.condition !== "mom_60 < 0")
    failures.push(`window condition ${window.condition}`);
  await page
    .getByRole("status")
    .getByText("outcomes hidden while shading")
    .waitFor();
  const hash = new URLSearchParams(new URL(page.url()).hash.slice(1));
  if (hash.get("w") !== "mom_60 < 0")
    failures.push(`address lacks the condition: ${page.url()}`);

  // Step from the start of the timeline: next, next, then back to the first.
  await page.keyboard.press("Escape");
  await page.keyboard.press("a");
  await page.waitForTimeout(600);
  const whole = new URLSearchParams(new URL(page.url()).hash.slice(1)).get("a");
  const status = page.getByRole("status");
  const step = async (name, settle = true) => {
    const before = await status.innerText();
    await page.getByRole("button", { name }).click();
    await page.waitForFunction((text) => {
      const readout = document.querySelector(".archive-status");
      return readout && readout.innerText !== text;
    }, before);
    await status.getByText(/held 10 scheduled min/).waitFor({ timeout: 10000 });
    if (settle) await page.waitForTimeout(600); // the view animates, then the address follows
    const stop = (await status.innerText()).match(
      /\d{4}-\d\d-\d\d \d\d:\d\d/,
    )?.[0];
    return {
      stop,
      a: new URLSearchParams(new URL(page.url()).hash.slice(1)).get("a"),
    };
  };
  // Press Next a second time while the first jump is still animating (before 220 ms):
  // the stretch cursor must advance to the second stretch instead of repeating the first.
  const first = await step("Next stretch", false);
  const second = await step("Next stretch", true);
  const back = await step("Previous stretch", true);
  if (!first.stop || first.stop === second.stop || back.stop !== first.stop)
    failures.push(`stepping: ${JSON.stringify({ first, second, back })}`);
  if (second.a === back.a)
    failures.push(
      `the view did not follow the stretches: ${second.a} ${back.a}`,
    );

  // A jump answered after a newer command, even while that command still animates, is
  // dropped: the view settles on the full range.
  const start = () =>
    new URLSearchParams(new URL(page.url()).hash.slice(1)).get("a");
  let release;
  const gate = new Promise((resolve) => (release = resolve));
  await page.route("**/api/panel/find*", async (route) => {
    await gate;
    await route.continue();
  });
  const answered = page.waitForResponse((r) =>
    r.url().includes("/api/panel/find"),
  );
  await page.getByRole("button", { name: "Next stretch" }).click();
  await page.waitForTimeout(200);
  await page.keyboard.press("a");
  release(); // answered within the 220 ms animation of the full range
  await answered;
  await page.waitForTimeout(800);
  const moved = start();
  if (moved === back.a || moved !== whole)
    failures.push(`a late jump moved the view: ${back.a} ${whole} ${moved}`);

  // The same for a Shift-drag zoom: first where it lands with no jump pending, then with
  // a jump answered during its animation.
  const zoomIn = async () => {
    await page.keyboard.down("Shift");
    await page.mouse.move(500, 450);
    await page.mouse.down();
    await page.mouse.move(650, 450, { steps: 5 });
    await page.mouse.move(800, 450, { steps: 5 });
    await page.mouse.up();
    await page.keyboard.up("Shift");
  };
  await page.keyboard.press("a");
  await page.waitForTimeout(600);
  await page.unroute("**/api/panel/find*");
  await zoomIn();
  await page.waitForTimeout(800);
  const zoomed = start();
  await page.keyboard.press("a");
  await page.waitForTimeout(600);
  let releaseZoom;
  const zoomGate = new Promise((resolve) => (releaseZoom = resolve));
  await page.route("**/api/panel/find*", async (route) => {
    await zoomGate;
    await route.continue();
  });
  const zoomAnswered = page.waitForResponse((r) =>
    r.url().includes("/api/panel/find"),
  );
  await page.getByRole("button", { name: "Next stretch" }).click();
  await page.waitForTimeout(200);
  await zoomIn();
  releaseZoom(); // answered within the zoom's animation
  await zoomAnswered;
  await page.waitForTimeout(800);
  if (zoomed === whole || start() !== zoomed)
    failures.push(
      `a late jump overrode a Shift-drag zoom: ${whole} ${zoomed} ${start()}`,
    );
  await page.unroute("**/api/panel/find*");

  // A pan that settles after a newer jump was asked for must not cancel that jump.
  let releasePan;
  const panGate = new Promise((resolve) => (releasePan = resolve));
  await page.route("**/api/panel/find*", async (route) => {
    await panGate;
    await route.continue();
  });
  const panAnswered = page.waitForResponse((r) =>
    r.url().includes("/api/panel/find"),
  );
  await page.mouse.move(700, 450);
  await page.mouse.down();
  await page.mouse.move(600, 450, { steps: 4 });
  await page.mouse.up();
  await page.keyboard.press("."); // within the pan's 140 ms settle
  await page.waitForTimeout(400);
  const panned = start();
  releasePan();
  await panAnswered;
  await page.waitForTimeout(800);
  if (start() === panned)
    failures.push(`a settled pan cancelled a newer jump: ${panned}`);
  await page.unroute("**/api/panel/find*");
  // Back to the range the address test below expects.
  await page.keyboard.press("a");
  await page.waitForTimeout(600);

  // The address alone restores the condition and range, without stored settings.
  const address = page.url();
  const fresh = await browser.newPage({
    viewport: { width: 1400, height: 900 },
  });
  await fresh.goto(address);
  await fresh.getByRole("button", { name: "Where ✓" }).waitFor();
  await fresh.getByText(/Shaded where mom_60 < 0 held/).waitFor();
  const restored = new URLSearchParams(new URL(fresh.url()).hash.slice(1));
  if (restored.get("w") !== "mom_60 < 0" || restored.get("a") !== moved)
    failures.push(`the address did not restore: ${fresh.url()}`);
  await fresh.close();

  await page.keyboard.press("w");
  await sheet.getByRole("button", { name: "Show 2010–2018" }).click();
  const card = sheet.getByRole("region", { name: "What followed" });
  await card
    .getByText("What followed · 2010 to 2018")
    .waitFor({ timeout: 20000 });
  await card.getByText(/Look 1 in the log/).waitFor();
  // Choosing another breakdown horizon reads the same card: no new look.
  const row2018 = () => card.getByRole("row", { name: /^2018/ }).innerText();
  const at60 = await row2018();
  await card.getByLabel("Breakdown horizon").selectOption("15");
  const at15 = await row2018();
  if (at15 === at60)
    failures.push(`the 15-minute breakdown repeats the 60-minute one: ${at15}`);
  if (!(await card.getByText("fwd vol").count()))
    failures.push("the card lacks forward volatility");
  await card.getByText(/Look 1 in the log/).waitFor();

  // A check with non-default settings (All products, Enter at the close) reloaded WHILE IN
  // FLIGHT (after the server logs it, before any error fires) keeps its recovery action
  // even after completing another play read AND when it is the oldest of >24 unresolved
  // failed reads; retrying replays All products + close entry + the original ID, survives
  // a 500 across close/reopen, and recovers Look 2 with one check in the log.
  aborting = true;
  let checkAttempt = 0;
  let firstCheckId = "";
  let retryCheckId = "";
  let releaseFail;
  const failGate = new Promise((resolve) => (releaseFail = resolve));
  let serverLogged;
  const loggedGate = new Promise((resolve) => (serverLogged = resolve));
  let releaseInflight;
  const inflightGate = new Promise((resolve) => (releaseInflight = resolve));
  await sheet.getByLabel("Products").selectOption("all");
  await sheet.getByLabel("Entry").selectOption("close");
  // If both full and compact sessionStorage writes fail before submission, no POST is
  // sent so an unrecoverable check is never logged.
  let blockedPosts = 0;
  await page.evaluate(() => {
    window.__origSetItem = Storage.prototype.setItem;
    Storage.prototype.setItem = function (k, v) {
      if (k === "trading1s.panel.reads.v1")
        throw new DOMException("Quota exceeded", "QuotaExceededError");
      return window.__origSetItem.call(this, k, v);
    };
  });
  await page.route("**/api/panel/outcomes*", async (route) => {
    blockedPosts += 1;
    await route.continue();
  });
  await sheet.getByRole("button", { name: "Check 2019–2022…" }).click();
  await sheet.getByText(/development comparison/).waitFor();
  await sheet.getByRole("button", { name: "Read 2019–2022" }).click();
  await sheet.getByText(/Could not save read recovery state/).waitFor();
  if (blockedPosts !== 0)
    failures.push(
      `sent ${blockedPosts} POST(s) after sessionStorage write failed`,
    );
  await page.unroute("**/api/panel/outcomes*");
  await page.evaluate(() => {
    Storage.prototype.setItem = window.__origSetItem;
  });
  // Now wire the lost-response/500 route and retry: logs Look 2 once.
  await page.route("**/api/panel/outcomes*", async (route) => {
    const reqUrl = new URL(route.request().url());
    const isCheck = reqUrl.searchParams.get("span") === "check";
    if (!isCheck) {
      await route.continue();
      return;
    }
    checkAttempt += 1;
    if (checkAttempt === 1) {
      firstCheckId = reqUrl.searchParams.get("read") || "";
      await route.fetch(); // logged on server (Look 2), held in flight until reload
      serverLogged();
      await inflightGate;
      await route.abort().catch(() => undefined);
    } else if (checkAttempt === 2) {
      await failGate;
      await route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({ error: "Research API failed" }),
      });
    } else {
      retryCheckId = reqUrl.searchParams.get("read") || "";
      await route.continue();
    }
  });
  await sheet
    .getByRole("button", { name: "Retry failed 2019–2022 check" })
    .click();
  await loggedGate;
  // Seed 25 newer unresolved failed records so the real check is the oldest of 26
  // unresolved reads; reload, then trigger a save via a play read and verify the real
  // check is never evicted and still sends its exact original read ID.
  await page.evaluate(() => {
    const key = "trading1s.panel.reads.v1";
    const list = JSON.parse(sessionStorage.getItem(key) || "[]");
    for (let i = 0; i < 25; i++)
      list.push({
        key: `synthetic-failed-${i}`,
        id: `synthetic-failed-${i}`,
        request: {
          chosen: ["NQ"],
          scope: "one",
          where: `mom_60 > ${i}`,
          span: "play",
          entry: "next_open",
          revision: "other-rev",
        },
        status: "failed",
        message: "synthetic failure",
        updatedAt: Date.now() + 1000 + i,
      });
    sessionStorage.setItem(key, JSON.stringify(list));
  });
  await page.reload();
  releaseInflight();
  await page.getByRole("button", { name: "Where ✓" }).waitFor();
  await page.keyboard.press("w");
  await sheet.getByText(/interrupted before its answer arrived/).waitFor();
  // Complete a separate play read on ES (Look 3): triggers saveRecords with 26 unresolved
  // entries; the real failed check (oldest) must survive eviction.
  await sheet.getByRole("button", { name: "Show 2010–2018" }).click();
  await card.getByText(/Look 3 in the log/).waitFor({ timeout: 20000 });
  await page.reload();
  await page.getByRole("button", { name: "Where ✓" }).waitFor();
  await page.keyboard.press("w");
  await sheet
    .getByRole("button", { name: "Retry failed 2019–2022 check" })
    .click();
  // Close and reopen Find before the 500 arrives: the reopened sheet must show the failure.
  await page.keyboard.press("Escape");
  await page.keyboard.press("w");
  releaseFail();
  await sheet.getByText("Research API failed").waitFor({ timeout: 20000 });
  await sheet
    .getByRole("button", { name: "Retry failed 2019–2022 check" })
    .click();
  await card.getByText(/2019 to 2022/).waitFor({ timeout: 20000 });
  await card.getByText(/in ES NQ\. Entry at the close\./).waitFor();
  await page.unroute("**/api/panel/outcomes*");
  if (!firstCheckId || retryCheckId !== firstCheckId)
    failures.push(
      `retried check changed read ID: ${firstCheckId} -> ${retryCheckId}`,
    );
  // Retrying the logged check returns its original look number and counts at Look 2.
  await card.getByText(/Look 2 in the log/).waitFor();
  await card.getByText(/2 looks, 1 check\./).waitFor();
  aborting = false;

  // A card that arrives after the sheet closed survives switching products AND a full
  // page refresh — even when sessionStorage quota rejects the full card payload and only
  // the compact recovery metadata is saved. Explicit View saved recovers Look 4 under its
  // original read ID, while failing recovery of an uncached check (500) preserves
  // delivered=true so a fresh confirmed check allocates a new ID and appends Look 5 (2nd check).
  let releaseCard;
  const cardGate = new Promise((resolve) => (releaseCard = resolve));
  let savedCardJson;
  await page.route("**/api/panel/outcomes*", async (route) => {
    await cardGate;
    const response = await route.fetch();
    savedCardJson = await response.json();
    await route.fulfill({ response });
  });
  const cardAnswered = page.waitForResponse((r) =>
    r.url().includes("/api/panel/outcomes"),
  );
  await sheet.getByRole("button", { name: "Show 2010–2018" }).click();
  await page.keyboard.press("Escape");
  // On another product, the pending read still allows no second one.
  const menu = page.getByRole("button", { name: "Menu", exact: true });
  const product = page
    .getByRole("navigation", { name: "Page navigation" })
    .getByLabel("Product");
  await menu.click();
  await product.selectOption("NQ");
  await page.getByText("Research panel · one minute").waitFor();
  await page.keyboard.press("w");
  if (
    !(await sheet.getByRole("button", { name: "Show 2010–2018" }).isDisabled())
  )
    failures.push("a second read was allowed while one was pending");
  await page.keyboard.press("Escape");
  // Force the full sessionStorage write (holding the card payload) to hit quota while
  // allowing the compact recovery fallback write to succeed.
  await page.evaluate(() => {
    const orig = Storage.prototype.setItem;
    Storage.prototype.setItem = function (k, v) {
      if (k === "trading1s.panel.reads.v1" && v.includes('"horizons"'))
        throw new DOMException("Quota exceeded", "QuotaExceededError");
      return orig.call(this, k, v);
    };
  });
  releaseCard();
  await cardAnswered;
  await page.unroute("**/api/panel/outcomes*");
  await menu.click();
  await product.selectOption("ES");
  await page.getByText("Research panel · one minute").waitFor();
  await page.reload();
  await page.getByRole("button", { name: "Where ✓" }).waitFor();
  await page.keyboard.press("w");
  await sheet
    .getByText(/could not be cached in this tab/)
    .first()
    .waitFor();
  const savedIds = await page.evaluate(() =>
    JSON.parse(sessionStorage.getItem("trading1s.panel.reads.v1") || "[]").map(
      (r) => ({ id: r.id, status: r.status, span: r.request.span }),
    ),
  );
  const uncachedCheckId = savedIds.find(
    (r) => r.span === "check" && r.status === "uncached",
  )?.id;
  if (!uncachedCheckId || uncachedCheckId !== firstCheckId)
    failures.push(
      `expected uncached check record with original ID ${firstCheckId}, got ${JSON.stringify(savedIds)}`,
    );
  // Fail recovery of the uncached check with 500: delivered=true must survive so the
  // button remains View saved and a fresh confirmed check still allocates a new ID.
  aborting = true;
  await page.route("**/api/panel/outcomes*", async (route) => {
    await route.fulfill({
      status: 500,
      contentType: "application/json",
      body: JSON.stringify({ error: "Recovery failed" }),
    });
  });
  await sheet
    .getByRole("button", { name: "View saved 2019–2022 check" })
    .click();
  await sheet.getByText("Recovery failed").waitFor({ timeout: 20000 });
  await sheet
    .getByRole("button", { name: "View saved 2019–2022 check" })
    .waitFor();
  await page.unroute("**/api/panel/outcomes*");
  aborting = false;
  // Explicit View saved on Look 4 recovers it without logging a new look.
  await sheet
    .getByRole("button", { name: "View saved 2010–2018 read" })
    .first()
    .click();
  await card.getByText(/Look 4 in the log/).waitFor({ timeout: 20000 });
  await card.getByText(/4 looks, 1 check\./).waitFor();
  // Confirming a fresh check with the same settings after that failed recovery hits the
  // real server with a NEW ID and logs Look 5 (2nd check).
  let freshCheckId = "";
  await page.route("**/api/panel/outcomes*", async (route) => {
    freshCheckId =
      new URL(route.request().url()).searchParams.get("read") || "";
    await route.continue();
  });
  await sheet.getByLabel("Products").selectOption("all");
  await sheet.getByLabel("Entry").selectOption("close");
  await sheet.getByRole("button", { name: "Check 2019–2022…" }).click();
  await sheet.getByRole("button", { name: "Read 2019–2022" }).click();
  await card.getByText(/Look 5 in the log/).waitFor({ timeout: 20000 });
  await card.getByText(/5 looks, 2 checks\./).waitFor();
  if (!freshCheckId || freshCheckId === uncachedCheckId)
    failures.push(
      `fresh confirmed check reused uncached check ID: ${uncachedCheckId} -> ${freshCheckId}`,
    );
  await page.unroute("**/api/panel/outcomes*");

  // A 409 conflict deletes the persisted record (strictly shrinking sessionStorage so
  // refresh cannot resurrect Retry), removes the Retry button, and consumes the check
  // confirmation so neither Retry nor Read 2019–2022 stays active.
  aborting = true;
  await page.route("**/api/panel/outcomes*", async (route) => {
    await route.fulfill({
      status: 409,
      contentType: "application/json",
      body: JSON.stringify({
        error: "That read ID belongs to another card: read the outcomes again",
      }),
    });
  });
  await sheet.getByRole("button", { name: "Check 2019–2022…" }).click();
  await sheet.getByRole("button", { name: "Read 2019–2022" }).click();
  await sheet.getByText(/belongs to another card/).waitFor({ timeout: 20000 });
  if (await sheet.getByRole("button", { name: /Retry failed/ }).count())
    failures.push("a 409 conflict left the Retry button active");
  if (await sheet.getByRole("button", { name: "Read 2019–2022" }).count())
    failures.push("a 409 conflict left the Read 2019–2022 confirmation active");
  await sheet.getByRole("button", { name: "Check 2019–2022…" }).waitFor();
  await sheet.getByText(/confirmed 2019–2022 check/).waitFor();
  await page.unroute("**/api/panel/outcomes*");
  // Reloading after the 409 must not reopen a Retry button.
  await page.reload();
  await page.getByRole("button", { name: "Where ✓" }).waitFor();
  await page.keyboard.press("w");
  if (await sheet.getByRole("button", { name: /Retry failed/ }).count())
    failures.push("reloading after a 409 reopened a Retry button");
  aborting = false;

  // Changing the shaded condition hides the previous condition's card, and a late response
  // for the old condition must not appear beside the newly shaded one.
  let releaseOldCond;
  const oldCondGate = new Promise((resolve) => (releaseOldCond = resolve));
  await page.route("**/api/panel/outcomes*", async (route) => {
    await oldCondGate;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        ...savedCardJson,
        look: { number: 98, condition_looks: 98, condition_checks: 1 },
      }),
    });
  });
  await sheet.getByRole("button", { name: "Show 2010–2018" }).click();
  await sheet.getByLabel("Operator of clause 1").selectOption(">");
  await sheet.getByRole("button", { name: "Shade" }).click();
  if (await card.count())
    failures.push("a saved card remained beside a different shaded condition");
  releaseOldCond();
  await page.waitForTimeout(300);
  if (await card.count())
    failures.push(
      "a late card for the old condition appeared beside a different shaded condition",
    );
  await page.unroute("**/api/panel/outcomes*");
  // Switch back to mom_60 < 0 before the rebuild check.
  await sheet.getByLabel("Operator of clause 1").selectOption("<");
  await sheet.getByRole("button", { name: "Shade" }).click();
  await card.getByText(/Look 98 in the log/).waitFor();

  // A failed ES retry returning a rebuild 409 AFTER switching to NQ must not reload NQ's
  // workspace or discard an open Find draft on NQ.
  aborting = true;
  let releaseCrossStale;
  const crossStaleGate = new Promise(
    (resolve) => (releaseCrossStale = resolve),
  );
  let crossAttempt = 0;
  await page.route("**/api/panel/outcomes*", async (route) => {
    crossAttempt += 1;
    if (crossAttempt === 1) {
      await route.abort();
    } else {
      await crossStaleGate;
      await route.fulfill({
        status: 409,
        contentType: "application/json",
        body: JSON.stringify({
          error: "The ES panel was rebuilt: reload the page",
        }),
      });
    }
  });
  await sheet.getByRole("button", { name: "Check 2019–2022…" }).click();
  await sheet.getByRole("button", { name: "Read 2019–2022" }).click();
  await sheet
    .getByRole("button", { name: "Retry failed 2019–2022 check" })
    .waitFor({ timeout: 20000 });
  await sheet
    .getByRole("button", { name: "Retry failed 2019–2022 check" })
    .click();
  await page.keyboard.press("Escape");
  await product.selectOption("NQ");
  await page.getByText("Research panel · one minute").waitFor();
  await page.keyboard.press("w");
  await sheet.getByLabel("Value of clause 1").fill("42");
  let crossReloaded = false;
  await page.route("**/api/panel/timeline*", async (route) => {
    crossReloaded = true;
    await route.continue();
  });
  releaseCrossStale();
  await page.waitForTimeout(300);
  if (
    crossReloaded ||
    (await sheet.getByLabel("Value of clause 1").inputValue()) !== "42"
  )
    failures.push(
      "a late ES rebuild 409 reloaded NQ's workspace or discarded its Find draft",
    );
  await page.unroute("**/api/panel/outcomes*");
  await page.unroute("**/api/panel/timeline*");
  await page.keyboard.press("Escape");
  await menu.click();
  await product.selectOption("ES");
  await page.getByText("Research panel · one minute").waitFor();
  await page.keyboard.press("w");

  // A failed check followed by a primary-product rebuild while still on ES returns 409,
  // reloads the timeline to the new revision, hides the old card and clears Retry.
  let staleAttempt = 0;
  await page.route("**/api/panel/outcomes*", async (route) => {
    staleAttempt += 1;
    if (staleAttempt === 1) {
      await route.abort();
    } else {
      await route.fulfill({
        status: 409,
        contentType: "application/json",
        body: JSON.stringify({
          error: "The ES panel was rebuilt: reload the page",
        }),
      });
    }
  });
  await sheet.getByRole("button", { name: "Check 2019–2022…" }).click();
  await sheet.getByRole("button", { name: "Read 2019–2022" }).click();
  await sheet
    .getByRole("button", { name: "Retry failed 2019–2022 check" })
    .waitFor({ timeout: 20000 });
  await page.route("**/api/panel/timeline*", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.revision = `${body.revision}.rebuilt`;
    await route
      .fulfill({ response, body: JSON.stringify(body) })
      .catch(() => {});
  });
  await page.route("**/api/panel/window*", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.revision = `${body.revision}.rebuilt`;
    await route
      .fulfill({ response, body: JSON.stringify(body) })
      .catch(() => {});
  });
  const reloaded = page.waitForResponse((r) =>
    r.url().includes("/api/panel/timeline"),
  );
  await sheet
    .getByRole("button", { name: "Retry failed 2019–2022 check" })
    .click();
  await reloaded;
  await page.getByText("Research panel · one minute").waitFor();
  await page.keyboard.press("w");
  if (await card.count())
    failures.push("a rebuilt panel displayed the previous revision's card");
  if (await sheet.getByRole("button", { name: /Retry failed/ }).count())
    failures.push("a primary-panel rebuild left the Retry button active");
  await page.unroute("**/api/panel/outcomes*");
  await page.unroute("**/api/panel/window*");
  await page.unroute("**/api/panel/timeline*");
  aborting = false;

  // A late stretch response for ES returning a changed revision after switching to NQ
  // must not reload NQ's workspace or close its open sheet.
  await page.keyboard.press("Escape");
  let releaseOldJump;
  const oldJumpGate = new Promise((resolve) => (releaseOldJump = resolve));
  await page.route("**/api/panel/find*", async (route) => {
    await oldJumpGate;
    await route
      .fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          revision: "stale-es-revision",
          at: null,
          until: null,
        }),
      })
      .catch(() => undefined);
  });
  await page.getByRole("button", { name: "Next stretch" }).click();
  await page.waitForTimeout(100);
  await product.selectOption("NQ");
  await page.getByText("Research panel · one minute").waitFor();
  await page.keyboard.press("w");
  await sheet.waitFor();
  let nqReloaded = false;
  await page.route("**/api/panel/timeline*", async (route) => {
    nqReloaded = true;
    await route.continue();
  });
  releaseOldJump();
  await page.waitForTimeout(300);
  if (nqReloaded || !(await sheet.isVisible()))
    failures.push("a late ES stretch response reloaded the NQ workspace");
  await page.unroute("**/api/panel/find*");
  await page.unroute("**/api/panel/timeline*");

  // Long clearing date (e.g. GC Thanksgiving 2021-11-26, 38h45m across two segments): in
  // daily buckets, the condition strip and chart shading must share the exact same left edge.
  const longPage = await browser.newPage({
    viewport: { width: 1400, height: 900 },
  });
  longPage.on("pageerror", (error) =>
    failures.push(`long-day page error: ${error.message}`),
  );
  const d1Start = 1637708400; // 2021-11-23 23:00 UTC (23h session)
  const d1End = d1Start + 23 * 3600;
  const d2s1Start = d1End + 3600; // 19h segment
  const d2s1End = d2s1Start + 19 * 3600;
  const d2s2Start = d2s1End + 5 * 3600; // 19h45m segment -> 38h45m total
  const d2s2End = d2s2Start + 19 * 3600 + 45 * 60;
  await longPage.route("**/api/panel/timeline*", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.sessions = [
      { day: "2021-11-24", segments: [[d1Start, d1End]] },
      {
        day: "2021-11-26",
        segments: [
          [d2s1Start, d2s1End],
          [d2s2Start, d2s2End],
        ],
      },
    ];
    body.ladders = [];
    body.rolls = [];
    await route.fulfill({ response, body: JSON.stringify(body) });
  });
  await longPage.route("**/api/panel/window*", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.start = d1Start;
    body.end = d2s2End;
    body.step = 86400;
    body.t = [d1End, d2s2End];
    body.quality = [0, 0];
    body.o = [1800, 1805];
    body.h = [1810, 1815];
    body.l = [1795, 1800];
    body.c = [1805, 1812];
    body.v = [1000, 2000];
    body.columns = {};
    body.labels = {};
    body.ladders = {};
    body.match = [0, 1];
    body.match_start = [d1Start, d2s1Start];
    body.condition = "mom_60 < 0";
    await route.fulfill({ response, body: JSON.stringify(body) });
  });
  await longPage.goto(`${base}/panel/?archive=1#p=ES&c=&w=mom_60+%3C+0`);
  await longPage.getByText(/Shaded where mom_60 < 0 held/).waitFor();
  await longPage.getByLabel("Bucket resolution").selectOption("86400");
  await longPage.keyboard.press("a");
  await longPage.waitForTimeout(500);
  const edges = await longPage.evaluate(() => {
    const canvas = document.querySelector("canvas");
    if (!canvas) return null;
    const ctx = canvas.getContext("2d");
    if (!ctx) return null;
    const { width, height } = canvas;
    const img = ctx.getImageData(0, 0, width, height).data;
    const findBlue = (y) => {
      // Skip the leftmost 120 px where the strip label "condition" sits.
      for (let x = 120; x < width - 70; x++) {
        const idx = (y * width + x) * 4;
        const r = img[idx],
          g = img[idx + 1],
          b = img[idx + 2];
        if (b - r > 18 && b > 50 && g > 30) return x;
      }
      return -1;
    };
    const bandX = findBlue(Math.floor(height * 0.25));
    // Scan bottom 20% of canvas for the solid #38bdf8 condition strip row.
    let stripX = -1;
    for (let y = Math.floor(height * 0.8); y < height - 5; y++) {
      for (let x = 120; x < width - 70; x++) {
        const idx = (y * width + x) * 4;
        const r = img[idx],
          g = img[idx + 1],
          b = img[idx + 2];
        if (r < 90 && g > 150 && b > 210) {
          stripX = x;
          break;
        }
      }
      if (stripX >= 0) break;
    }
    return { bandX, stripX };
  });
  if (
    !edges ||
    edges.bandX < 0 ||
    edges.stripX < 0 ||
    Math.abs(edges.bandX - edges.stripX) > 3
  )
    failures.push(
      `long clearing date strip/band left edges disagreed: ${JSON.stringify(edges)}`,
    );
  // Hover inside the first segment of the 38h45m clearing date (more than 24h before its
  // close): cursor hit-testing must still resolve the daily bucket and draw its OHLC legend.
  const firstSegX = await longPage.evaluate((bandX) => {
    const canvas = document.querySelector("canvas");
    const rect = canvas.getBoundingClientRect();
    const ratio = canvas.width / rect.width;
    return rect.left + bandX / ratio + 25;
  }, edges.bandX);
  await longPage.mouse.move(firstSegX, 250);
  await longPage.waitForTimeout(150);
  const topHasHighlight = await longPage.evaluate((bandX) => {
    const canvases = document.querySelectorAll("canvas");
    const top = canvases[1];
    if (!top) return false;
    const ctx = top.getContext("2d");
    if (!ctx) return false;
    const img = ctx.getImageData(bandX + 10, 100, 1, 1).data;
    return img[3] > 0; // non-transparent bucket highlight on the top canvas
  }, edges.bandX);
  if (!topHasHighlight)
    failures.push(
      "hovering in the first segment of a 38h45m clearing date did not hit-test the daily bucket",
    );
  await longPage.close();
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
