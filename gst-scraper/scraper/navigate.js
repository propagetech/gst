const { logger } = require("../utils/logger");
const { sleep } = require("../utils/sleep");
const {
  getFinancialYear,
  getMonthName,
  getQuarter,
  formatPeriodLabel,
} = require("../utils/periods");
const { screenshot, dismissPostLoginModals } = require("./login");

const RETURN_DASHBOARD_XPATH =
  "/html/body/div[2]/div[2]/div/div[2]/div[2]/div/div[1]/div[3]/div[2]/div[1]/button";

/** Real returns host after clicking RETURN DASHBOARD */
const RETURNS_DASHBOARD_URL = "https://return.gst.gov.in/returns/auth/dashboard";

async function clickByText(page, texts, tagNames = ["a", "button", "span", "div", "input"]) {
  const list = Array.isArray(texts) ? texts : [texts];
  return page.evaluate(
    ({ list, tagNames }) => {
      const nodes = Array.from(document.querySelectorAll(tagNames.join(",")));
      for (const text of list) {
        const needle = text.toLowerCase().replace(/\s+/g, " ").trim();
        const match = nodes.find((el) => {
          const t = (el.innerText || el.textContent || el.value || "")
            .replace(/\s+/g, " ")
            .trim()
            .toLowerCase();
          return t === needle || t.includes(needle);
        });
        if (match) {
          match.scrollIntoView({ block: "center", inline: "center" });
          match.click();
          return true;
        }
      }
      return false;
    },
    { list, tagNames }
  );
}

/**
 * Click an element by absolute XPath using a real Puppeteer mouse click.
 * Angular often ignores plain element.click() from page.evaluate.
 */
async function clickByXPath(page, xpath, label = "element") {
  const handle = await page.evaluateHandle((xp) => {
    return document.evaluate(
      xp,
      document,
      null,
      XPathResult.FIRST_ORDERED_NODE_TYPE,
      null
    ).singleNodeValue;
  }, xpath);

  const el = handle.asElement();
  if (!el) {
    await handle.dispose().catch(() => {});
    return false;
  }

  await el.evaluate((node) => {
    node.scrollIntoView({ block: "center", inline: "center" });
  });
  await sleep(400);

  try {
    await el.click({ delay: 80 });
    logger.success(`Clicked ${label} via XPath + Puppeteer click.`);
    await handle.dispose().catch(() => {});
    return true;
  } catch (error) {
    const box = await el.boundingBox().catch(() => null);
    await handle.dispose().catch(() => {});
    if (!box) {
      logger.warn(`${label} XPath found but not clickable: ${error.message}`);
      return false;
    }
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2, {
      delay: 80,
    });
    logger.success(`Clicked ${label} via mouse coordinates.`);
    return true;
  }
}

/**
 * True when the actual Returns Dashboard (FY / period selectors) is visible.
 * Welcome page (fowelcome) has "RETURN DASHBOARD" text but is NOT the dashboard.
 */
async function isReturnsDashboard(page) {
  return page.evaluate(() => {
    const text = (document.body?.innerText || "").toLowerCase();
    const url = window.location.href.toLowerCase();
    if (
      url.includes("fowelcome") ||
      url.includes("accessdenied") ||
      url.includes("feedback")
    ) {
      return false;
    }
    if (url.includes("return.gst.gov.in") && url.includes("/returns/")) {
      return true;
    }
    if (url.includes("/returns/auth/dashboard")) {
      return true;
    }
    const hasFy = text.includes("financial year");
    const hasPeriod =
      text.includes("return filing period") ||
      text.includes("file returns") ||
      text.includes("gstr-1");
    return hasFy || hasPeriod;
  });
}

/** Jump straight to the returns dashboard (use between months). */
async function goToReturnsDashboard(page) {
  const url = page.url().toLowerCase();
  if (
    url.includes("return.gst.gov.in/returns/auth/dashboard") &&
    (await isReturnsDashboard(page))
  ) {
    return true;
  }

  logger.info(`Navigating to ${RETURNS_DASHBOARD_URL}`);
  await page.goto(RETURNS_DASHBOARD_URL, {
    waitUntil: "domcontentloaded",
    timeout: 60000,
  });
  await sleep(2500);
  return isReturnsDashboard(page);
}

async function selectDropdownByLabel(page, labelHints, optionText) {
  return page.evaluate(
    ({ labelHints, optionText }) => {
      const hints = labelHints.map((h) => h.toLowerCase());
      const labels = Array.from(document.querySelectorAll("label, span, div, th"));
      let select = null;

      for (const label of labels) {
        const text = (label.innerText || "").toLowerCase();
        if (!hints.some((h) => text.includes(h))) {
          continue;
        }
        const container =
          label.closest("div, td, tr, form") || label.parentElement;
        select =
          (container && container.querySelector("select")) ||
          label.parentElement?.querySelector("select");
        if (select) {
          break;
        }
      }

      if (!select) {
        const allSelects = Array.from(document.querySelectorAll("select"));
        select = allSelects.find((s) =>
          Array.from(s.options).some((o) =>
            (o.textContent || "").includes(optionText)
          )
        );
      }

      if (!select) {
        return false;
      }

      const option = Array.from(select.options).find((o) => {
        const t = (o.textContent || "").trim();
        return t === optionText || t.includes(optionText);
      });
      if (!option) {
        return false;
      }

      select.value = option.value;
      select.dispatchEvent(new Event("change", { bubbles: true }));
      select.dispatchEvent(new Event("input", { bubbles: true }));
      return true;
    },
    { labelHints, optionText }
  );
}

/**
 * Click RETURN DASHBOARD using the exact portal button XPath.
 * XPath: /html/body/div[2]/div[2]/div/div[2]/div[2]/div/div[1]/div[3]/div[2]/div[1]/button
 */
async function clickReturnDashboardButton(page) {
  logger.info('Clicking "RETURN DASHBOARD" button...');

  try {
    await page.waitForFunction(
      (xp) =>
        !!document.evaluate(
          xp,
          document,
          null,
          XPathResult.FIRST_ORDERED_NODE_TYPE,
          null
        ).singleNodeValue,
      { timeout: 15000 },
      RETURN_DASHBOARD_XPATH
    );
  } catch {
    logger.warn("RETURN DASHBOARD XPath not visible yet.");
  }

  const navPromise = page
    .waitForNavigation({ waitUntil: "domcontentloaded", timeout: 25000 })
    .catch(() => null);

  let clicked = await clickByXPath(
    page,
    RETURN_DASHBOARD_XPATH,
    "RETURN DASHBOARD"
  );

  // Fallback: first button whose text includes RETURN DASHBOARD
  if (!clicked) {
    const handle = await page.evaluateHandle(() => {
      return Array.from(document.querySelectorAll("button")).find((b) => {
        const t = (b.innerText || b.textContent || "")
          .replace(/\s+/g, " ")
          .trim()
          .toLowerCase();
        return t.includes("return dashboard");
      });
    });
    const el = handle.asElement();
    if (el) {
      await el.click({ delay: 80 }).catch(async () => {
        const box = await el.boundingBox();
        if (box) {
          await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
        }
      });
      clicked = true;
      logger.success("Clicked RETURN DASHBOARD via button text lookup.");
    }
    await handle.dispose().catch(() => {});
  }

  const nav = await navPromise;
  await sleep(2500);

  if (nav || !(await page.url()).toLowerCase().includes("fowelcome")) {
    logger.success(`Left welcome page → ${page.url()}`);
    return true;
  }

  if (await isReturnsDashboard(page)) {
    return true;
  }

  // Direct URL fallbacks
  return goToReturnsDashboard(page);
}

/**
 * Open Returns Dashboard from the post-login welcome page.
 */
async function openReturnsDashboard(page) {
  logger.info("Opening Returns Dashboard...");

  if (await isReturnsDashboard(page)) {
    logger.success("Already on Returns Dashboard.");
    await screenshot(page, "returns-dashboard");
    return;
  }

  const url = page.url().toLowerCase();

  // Between months: never hunt for welcome-page button — go direct
  if (!url.includes("fowelcome")) {
    const ok = await goToReturnsDashboard(page);
    if (ok) {
      await screenshot(page, "returns-dashboard");
      logger.success(`Returns Dashboard ready. URL: ${page.url()}`);
      return;
    }
  }

  await dismissPostLoginModals(page);
  await sleep(500);

  const ok = await clickReturnDashboardButton(page);
  if (!ok && !(await goToReturnsDashboard(page))) {
    await screenshot(page, "returns-dashboard-missing");
    throw new Error(
      'Could not open Returns Dashboard. Click "RETURN DASHBOARD >" manually in the browser, then restart. Screenshot: screenshots/returns-dashboard-missing.png'
    );
  }

  try {
    await page.waitForFunction(
      () => {
        const text = (document.body?.innerText || "").toLowerCase();
        const urlNow = window.location.href.toLowerCase();
        if (urlNow.includes("fowelcome") || urlNow.includes("accessdenied")) {
          return false;
        }
        return (
          urlNow.includes("return.gst.gov.in") ||
          urlNow.includes("/returns/") ||
          text.includes("financial year") ||
          text.includes("return filing period") ||
          text.includes("file returns") ||
          text.includes("gstr-1")
        );
      },
      { timeout: 30000 }
    );
  } catch (error) {
    await screenshot(page, "returns-dashboard-timeout");
    logger.warn("Waiting timed out — forcing return.gst.gov.in dashboard ...");
    await goToReturnsDashboard(page);
    if (!(await isReturnsDashboard(page))) {
      throw new Error(
        `Timed out waiting for Returns Dashboard after click. Screenshot: screenshots/returns-dashboard-timeout.png (${error.message})`
      );
    }
  }

  await sleep(1500);
  await screenshot(page, "returns-dashboard");
  logger.success(`Returns Dashboard ready. URL: ${page.url()}`);
}

/**
 * Select FY / Quarter / Month for a return period and click Search.
 */
async function selectReturnPeriod(page, period) {
  const fy = getFinancialYear(period);
  const quarter = getQuarter(period);
  const monthName = getMonthName(period);
  const label = formatPeriodLabel(period);

  logger.info(`Selecting period ${period} (${label}) → FY ${fy}, ${monthName}`);

  if (!(await isReturnsDashboard(page))) {
    await openReturnsDashboard(page);
  }

  const fyOk = await selectDropdownByLabel(
    page,
    ["financial year", "fin year", "fy"],
    fy
  );
  await sleep(800);

  await selectDropdownByLabel(
    page,
    ["return filing period", "quarter", "period"],
    quarter
  );
  await sleep(500);

  let monthOk = await selectDropdownByLabel(
    page,
    ["return filing period", "month", "period"],
    monthName
  );
  await sleep(500);

  if (!monthOk) {
    monthOk = await selectDropdownByLabel(
      page,
      ["return filing period", "month", "period"],
      `${monthName.substring(0, 3)}-${String(period).slice(2)}`
    );
  }

  // Period not in dropdowns → skip to next month (do not throw)
  if (!fyOk && !monthOk) {
    logger.warn(`Period ${period} not available in dropdowns — skipping.`);
    await screenshot(page, `period-missing-${period}`);
    return { ok: false, reason: "period_not_in_dropdown" };
  }

  const searched = await clickByText(page, ["SEARCH", "Search"]);
  if (!searched) {
    const searchBtn =
      (await page.$("#search")) || (await page.$('button[type="submit"]'));
    if (searchBtn) {
      await searchBtn.click();
    }
  }

  await sleep(2500);

  if (!fyOk) {
    logger.warn(
      `Could not confidently select FY for ${period}. Continuing — verify UI if scrape is empty.`
    );
  }

  await screenshot(page, `period-${period}`);
  return { ok: true };
}

/**
 * Open GSTR-1 for the currently selected period (View / Prepare Online).
 */
async function openGstr1(page, period) {
  logger.info(`Opening GSTR-1 for ${period}...`);

  const clicked = await page.evaluate(() => {
    const needles = ["gstr-1", "gstr1", "outward supplies"];
    const nodes = Array.from(
      document.querySelectorAll("a, button, span, div, td")
    );

    for (const el of nodes) {
      const text = (el.innerText || el.textContent || "").trim().toLowerCase();
      if (!needles.some((n) => text.includes(n))) {
        continue;
      }
      const row = el.closest("tr, .tile, .card, div") || el.parentElement;
      const viewBtn = row
        ? Array.from(row.querySelectorAll("a, button, span")).find((b) => {
            const t = (b.innerText || "").toLowerCase();
            return t.includes("view") || t.includes("prepare");
          })
        : null;
      (viewBtn || el).click();
      return true;
    }
    return false;
  });

  if (!clicked) {
    await screenshot(page, `gstr1-missing-${period}`);
    logger.warn(`GSTR-1 not found for ${period} — skipping to next month.`);
    return false;
  }

  await sleep(3000);

  await clickByText(page, ["YES", "Yes", "OK", "Ok", "PROCEED", "Proceed"]).catch(
    () => false
  );
  await sleep(1500);

  await screenshot(page, `gstr1-open-${period}`);
  logger.success(`GSTR-1 opened for ${period}`);
  return true;
}

/**
 * After each month (found or not): go back to returns dashboard and continue.
 */
async function backToDashboard(page) {
  logger.info("Returning to Returns Dashboard for next month...");
  await clickByText(page, ["Back", "BACK", "Returns Dashboard"]).catch(() => false);
  await sleep(1000);

  const ok = await goToReturnsDashboard(page);
  if (!ok) {
    logger.warn("Direct returns URL failed — retrying openReturnsDashboard.");
    await openReturnsDashboard(page).catch(() => {});
  }
  await sleep(1000);
}

module.exports = {
  openReturnsDashboard,
  selectReturnPeriod,
  openGstr1,
  backToDashboard,
  clickByText,
  isReturnsDashboard,
  goToReturnsDashboard,
  RETURNS_DASHBOARD_URL,
};
