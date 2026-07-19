const fs = require("fs");
const path = require("path");
const { logger } = require("../utils/logger");
const { sleep } = require("../utils/sleep");

const OUTPUT_DIR = path.join(__dirname, "..", "output");

function ensureOutputDir() {
  if (!fs.existsSync(OUTPUT_DIR)) {
    fs.mkdirSync(OUTPUT_DIR, { recursive: true });
  }
}

/**
 * Persist raw scrape payload as JSON (checkpoint / debug).
 */
function saveRawJson(allInvoices, filename = "gst_invoices_raw.json") {
  ensureOutputDir();
  const filePath = path.join(OUTPUT_DIR, filename);
  fs.writeFileSync(filePath, JSON.stringify(allInvoices, null, 2), "utf8");
  logger.info(`Raw JSON saved: ${filePath}`);
  return filePath;
}

/**
 * Save incremental checkpoint after each successful month.
 */
function saveCheckpoint(allInvoices, period) {
  ensureOutputDir();
  const filePath = path.join(OUTPUT_DIR, "checkpoint.json");
  fs.writeFileSync(
    filePath,
    JSON.stringify(
      {
        updatedAt: new Date().toISOString(),
        lastPeriod: period,
        count: allInvoices.length,
        invoices: allInvoices,
      },
      null,
      2
    ),
    "utf8"
  );
  return filePath;
}

function loadCheckpoint() {
  const filePath = path.join(OUTPUT_DIR, "checkpoint.json");
  if (!fs.existsSync(filePath)) {
    return null;
  }
  try {
    return JSON.parse(fs.readFileSync(filePath, "utf8"));
  } catch {
    return null;
  }
}

/**
 * Attempt to click the portal's official GSTR-1 JSON/Download control if present.
 * Returns downloaded file path or null.
 */
async function tryPortalDownload(page, period) {
  const downloadDir = path.join(OUTPUT_DIR, "downloads");
  ensureOutputDir();
  if (!fs.existsSync(downloadDir)) {
    fs.mkdirSync(downloadDir, { recursive: true });
  }

  const client = await page.target().createCDPSession();
  await client.send("Page.setDownloadBehavior", {
    behavior: "allow",
    downloadPath: downloadDir,
  });

  const clicked = await page.evaluate(() => {
    const needles = ["download", "generate json", "json", "export"];
    const nodes = Array.from(document.querySelectorAll("a, button, span"));
    const match = nodes.find((el) => {
      const t = (el.innerText || "").trim().toLowerCase();
      return needles.some((n) => t === n || t.includes(n));
    });
    if (match) {
      match.click();
      return true;
    }
    return false;
  });

  if (!clicked) {
    return null;
  }

  logger.info(`Triggered portal download control for ${period}`);
  await sleep(4000);

  const files = fs
    .readdirSync(downloadDir)
    .filter((f) => f.endsWith(".json") || f.endsWith(".zip"))
    .map((f) => ({
      name: f,
      mtime: fs.statSync(path.join(downloadDir, f)).mtimeMs,
    }))
    .sort((a, b) => b.mtime - a.mtime);

  if (files.length === 0) {
    return null;
  }

  return path.join(downloadDir, files[0].name);
}

module.exports = {
  saveRawJson,
  saveCheckpoint,
  loadCheckpoint,
  tryPortalDownload,
};
