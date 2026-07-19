const path = require("path");
require("dotenv").config({ path: path.join(__dirname, ".env") });

const puppeteer = require("puppeteer");
const cliProgress = require("cli-progress");

const { logger } = require("./utils/logger");
const { generatePeriods, formatPeriodLabel } = require("./utils/periods");
const { writeExcel } = require("./utils/excel");
const { login, screenshot, dismissPostLoginModals } = require("./scraper/login");
const {
  openReturnsDashboard,
  selectReturnPeriod,
  openGstr1,
  backToDashboard,
} = require("./scraper/navigate");
const {
  extractB2bInvoices,
  createNetworkCapture,
} = require("./scraper/extract");
const {
  saveRawJson,
  saveCheckpoint,
  loadCheckpoint,
} = require("./scraper/download");

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function requireEnv(name) {
  const value = process.env[name];
  if (!value || String(value).includes("REPLACE_WITH")) {
    throw new Error(`Missing or placeholder value for ${name} in .env`);
  }
  return value.trim();
}

async function main() {
  const gstin = requireEnv("GSTIN");
  const startPeriod = process.env.START_PERIOD || "052017";
  const endPeriod = process.env.END_PERIOD || "072026";
  const tenantFilter = process.env.TENANT_FILTER || "PVR";
  const headless = String(process.env.HEADLESS || "false").toLowerCase() === "true";

  requireEnv("GST_USERNAME");
  requireEnv("GST_PASSWORD");

  const periods = generatePeriods(startPeriod, endPeriod);

  console.log("");
  console.log("GST Scraper");
  console.log("===========");
  console.log(`GSTIN         : ${gstin}`);
  console.log(`Tenant filter : ${tenantFilter}`);
  console.log(
    `Period        : ${formatPeriodLabel(startPeriod)} → ${formatPeriodLabel(endPeriod)} (${periods.length} months)`
  );
  console.log(`Headless      : ${headless}`);
  console.log("");

  const browser = await puppeteer.launch({
    headless: headless ? "new" : false,
    defaultViewport: { width: 1440, height: 900 },
    args: [
      "--start-maximized",
      "--disable-blink-features=AutomationControlled",
      "--no-sandbox",
    ],
  });

  const page = await browser.newPage();
  await page.setUserAgent(
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
  );
  page.setDefaultTimeout(60000);
  page.setDefaultNavigationTimeout(120000);

  const networkCapture = createNetworkCapture();
  networkCapture.attach(page);

  let allInvoices = [];
  const checkpoint = loadCheckpoint();
  let startIndex = 0;

  if (checkpoint?.invoices?.length && checkpoint.lastPeriod) {
    const idx = periods.indexOf(checkpoint.lastPeriod);
    if (idx >= 0) {
      allInvoices = checkpoint.invoices;
      startIndex = idx + 1;
      logger.info(
        `Resuming from checkpoint after ${checkpoint.lastPeriod} (${allInvoices.length} invoices so far)`
      );
    }
  }

  try {
    await login(page);

    logger.info("Dismissing any Aadhaar / KYC popup...");
    await dismissPostLoginModals(page);

    logger.info("Moving from welcome page → Returns Dashboard...");
    await openReturnsDashboard(page);

    // Confirm GSTIN if multi-GSTIN account shows a picker (avoid clicking random GSTIN text)
    await page.evaluate((gstinValue) => {
      const el = Array.from(
        document.querySelectorAll("a, button, select option")
      ).find((node) => (node.innerText || node.textContent || "").includes(gstinValue));
      if (el && el.tagName !== "OPTION") {
        el.click();
      }
    }, gstin);
    await sleep(1000);

    const progress = new cliProgress.SingleBar(
      {
        format:
          "Scraping |{bar}| {percentage}% | {value}/{total} | {period} | invoices:{invoices}",
        barCompleteChar: "\u2588",
        barIncompleteChar: "\u2591",
        hideCursor: true,
      },
      cliProgress.Presets.shades_classic
    );

    progress.start(periods.length, startIndex, {
      period: "------",
      invoices: String(allInvoices.length),
    });

    let skippedMonths = 0;
    let scrapedMonths = 0;

    for (let i = startIndex; i < periods.length; i += 1) {
      const period = periods[i];
      progress.update(i, {
        period,
        invoices: String(allInvoices.length),
      });

      try {
        const selected = await selectReturnPeriod(page, period);
        if (!selected?.ok) {
          skippedMonths += 1;
          logger.warn(`⏭ Skipping ${period} (period not available)`);
          await backToDashboard(page).catch(() => {});
          progress.update(i + 1, {
            period,
            invoices: String(allInvoices.length),
          });
          continue;
        }

        const opened = await openGstr1(page, period);
        if (!opened) {
          skippedMonths += 1;
          logger.warn(`⏭ Skipping ${period} (GSTR-1 not found)`);
          await backToDashboard(page).catch(() => {});
          progress.update(i + 1, {
            period,
            invoices: String(allInvoices.length),
          });
          continue;
        }

        const invoices = await extractB2bInvoices(page, period, networkCapture);
        if (invoices.length === 0) {
          skippedMonths += 1;
          logger.warn(`⏭ Skipping ${period} (no B2B invoices) → next month`);
        } else {
          scrapedMonths += 1;
          allInvoices.push(...invoices);
          logger.success(
            `✓ ${period}: +${invoices.length} invoice(s) (total ${allInvoices.length})`
          );
        }

        saveCheckpoint(allInvoices, period);
        await backToDashboard(page);
        await sleep(1000);
      } catch (error) {
        skippedMonths += 1;
        progress.stop();
        logger.error(`⏭ Skipping ${period} after error: ${error.message}`);
        await screenshot(page, `error-${period}`);
        await backToDashboard(page).catch(() => {});
        progress.start(periods.length, i + 1, {
          period,
          invoices: String(allInvoices.length),
        });
      }

      progress.update(i + 1, {
        period,
        invoices: String(allInvoices.length),
      });
    }

    progress.stop();
    console.log("");
    logger.info(
      `Done looping months. Scraped: ${scrapedMonths}, Skipped: ${skippedMonths}, Invoices: ${allInvoices.length}`
    );
    saveRawJson(allInvoices);

    const result = await writeExcel(allInvoices, tenantFilter);
    logger.success(`Excel written: ${result.outputPath}`);
    logger.success(`Total invoices : ${result.total}`);
    logger.success(`PVR matches    : ${result.pvrCount}`);
  } catch (error) {
    logger.error(error.message || String(error));
    await screenshot(page, "fatal-error").catch(() => {});
    throw error;
  } finally {
    // Keep browser open a moment so user can see final state when headed
    if (!headless) {
      logger.info("Closing browser in 3 seconds...");
      await sleep(3000);
    }
    await browser.close().catch(() => {});
  }
}

main().catch((error) => {
  console.error("\nFatal:", error.message || error);
  process.exit(1);
});
