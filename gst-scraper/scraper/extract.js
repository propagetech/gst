const { logger } = require("../utils/logger");
const { sleep } = require("../utils/sleep");
const { formatPeriodLabel } = require("../utils/periods");
const { clickByText } = require("./navigate");
const { screenshot } = require("./login");

/**
 * Open the B2B invoices section inside an open GSTR-1 return.
 */
async function openB2bSection(page) {
  const opened = await clickByText(page, [
    "4A, 4B, 4C, 6B, 6C - B2B Invoices",
    "B2B Invoices",
    "B2B",
    "4A",
  ]);

  if (!opened) {
    // Try tile / accordion patterns
    await page.evaluate(() => {
      const el = Array.from(document.querySelectorAll("a, button, span, div, li")).find(
        (node) => {
          const t = (node.innerText || "").toLowerCase();
          return t.includes("b2b") && (t.includes("invoice") || t.includes("4a"));
        }
      );
      if (el) {
        el.click();
      }
    });
  }

  await sleep(2000);
}

function normalizeHeader(text) {
  return String(text || "")
    .toLowerCase()
    .replace(/\s+/g, " ")
    .trim();
}

function mapHeaderIndex(headers) {
  const normalized = headers.map(normalizeHeader);
  const find = (...needles) =>
    normalized.findIndex((h) => needles.some((n) => h.includes(n)));

  return {
    ctin: find("gstin", "ctin", "receiver"),
    partyName: find("trade name", "legal name", "name of recipient", "recipient", "name"),
    billNo: find("invoice number", "invoice no", "inum", "bill no", "document number"),
    billDate: find("invoice date", "invoice dt", "idt", "bill date", "document date"),
    invoiceAmount: find("invoice value", "total invoice", "value", "inv value"),
    taxableValue: find("taxable", "taxable value", "txval"),
    placeOfSupply: find("place of supply", "pos"),
    invoiceType: find("invoice type", "inv type", "type"),
  };
}

function cell(cells, index) {
  if (index < 0 || index >= cells.length) {
    return "";
  }
  return String(cells[index] || "").trim();
}

function parseAmount(value) {
  if (value == null || value === "") {
    return 0;
  }
  const cleaned = String(value).replace(/[^0-9.-]/g, "");
  const num = Number(cleaned);
  return Number.isFinite(num) ? num : 0;
}

/**
 * Scrape B2B invoice rows from visible tables on the page.
 */
async function scrapeTables(page) {
  return page.evaluate(() => {
    const tables = Array.from(document.querySelectorAll("table"));
    const results = [];

    for (const table of tables) {
      const rows = Array.from(table.querySelectorAll("tr"));
      if (rows.length < 2) {
        continue;
      }

      const headerCells = Array.from(rows[0].querySelectorAll("th, td")).map((c) =>
        (c.innerText || "").trim()
      );
      const headerText = headerCells.join(" ").toLowerCase();

      // Skip unrelated summary tables
      const looksLikeInvoice =
        headerText.includes("invoice") ||
        headerText.includes("gstin") ||
        headerText.includes("ctin") ||
        headerText.includes("taxable") ||
        headerText.includes("recipient");

      if (!looksLikeInvoice && headerCells.length < 4) {
        continue;
      }

      for (let i = 1; i < rows.length; i += 1) {
        const cells = Array.from(rows[i].querySelectorAll("td")).map((c) =>
          (c.innerText || "").trim()
        );
        if (cells.length === 0 || cells.every((c) => !c)) {
          continue;
        }
        results.push({ headers: headerCells, cells });
      }
    }

    return results;
  });
}

/**
 * Also try to capture XHR/JSON payloads that the portal loads for B2B.
 * Call registerNetworkCapture(page) before opening GSTR-1 for best results.
 */
function createNetworkCapture() {
  const payloads = [];

  function attach(page) {
    page.on("response", async (response) => {
      try {
        const url = response.url().toLowerCase();
        const type = response.headers()["content-type"] || "";
        if (!type.includes("application/json")) {
          return;
        }
        if (
          !url.includes("gstr1") &&
          !url.includes("b2b") &&
          !url.includes("returns") &&
          !url.includes("invoice")
        ) {
          return;
        }
        const json = await response.json().catch(() => null);
        if (json) {
          payloads.push({ url: response.url(), json });
        }
      } catch {
        // ignore
      }
    });
  }

  function drain() {
    const copy = payloads.splice(0, payloads.length);
    return copy;
  }

  return { attach, drain, payloads };
}

function flattenB2bJson(data, retPeriod) {
  const rows = [];
  const parties = data?.b2b || data?.data?.b2b || [];

  if (!Array.isArray(parties)) {
    return rows;
  }

  for (const party of parties) {
    const ctin = party.ctin || "";
    const partyName = party.cname || party.trade_name || party.lgnm || "";
    for (const inv of party.inv || []) {
      const taxableValue = (inv.itms || []).reduce(
        (sum, item) => sum + Number(item.itm_det?.txval || 0),
        0
      );
      rows.push({
        nature: "B2B",
        retPeriod,
        month: formatPeriodLabel(retPeriod),
        ctin,
        partyName,
        billNo: inv.inum || "",
        billDate: inv.idt || "",
        invoiceAmount: inv.val != null ? Number(inv.val) : taxableValue,
        taxableValue,
        placeOfSupply: inv.pos || "",
        invoiceType: inv.inv_typ || "",
      });
    }
  }

  return rows;
}

function rowsFromNetwork(payloads, retPeriod) {
  const rows = [];
  for (const payload of payloads) {
    rows.push(...flattenB2bJson(payload.json, retPeriod));
  }
  return rows;
}

function rowsFromTables(tableRows, retPeriod) {
  const invoices = [];

  for (const row of tableRows) {
    const map = mapHeaderIndex(row.headers);
    const cells = row.cells;

    // Heuristic fallback when headers are missing/odd
    let ctin = cell(cells, map.ctin);
    let partyName = cell(cells, map.partyName);
    let billNo = cell(cells, map.billNo);
    let billDate = cell(cells, map.billDate);
    let invoiceAmount = parseAmount(cell(cells, map.invoiceAmount));
    let taxableValue = parseAmount(cell(cells, map.taxableValue));
    let placeOfSupply = cell(cells, map.placeOfSupply);
    let invoiceType = cell(cells, map.invoiceType);

    if (!billNo && cells.length >= 3) {
      // Common layout: GSTIN | Name | Invoice No | Date | Value ...
      const gstinLike = cells.find((c) => /^[0-9]{2}[A-Z0-9]{13}$/i.test(c));
      if (gstinLike) {
        ctin = ctin || gstinLike;
      }
    }

    if (!billNo && !ctin && invoiceAmount === 0) {
      continue;
    }

    invoices.push({
      nature: "B2B",
      retPeriod,
      month: formatPeriodLabel(retPeriod),
      ctin,
      partyName,
      billNo,
      billDate,
      invoiceAmount,
      taxableValue,
      placeOfSupply,
      invoiceType,
    });
  }

  return invoices;
}

/**
 * Extract B2B invoices for the currently open GSTR-1 period.
 */
async function extractB2bInvoices(page, period, networkCapture) {
  logger.info(`Extracting B2B invoices for ${period}...`);

  await openB2bSection(page);
  await sleep(1500);

  const networkRows = networkCapture
    ? rowsFromNetwork(networkCapture.drain(), period)
    : [];

  const tableData = await scrapeTables(page);
  const tableRows = rowsFromTables(tableData, period);

  // Prefer richer JSON payloads when available; fall back to DOM tables
  let invoices = networkRows.length > 0 ? networkRows : tableRows;

  // Deduplicate by CTIN + bill no + date
  const seen = new Set();
  invoices = invoices.filter((row) => {
    const key = `${row.ctin}|${row.billNo}|${row.billDate}|${row.invoiceAmount}`;
    if (seen.has(key)) {
      return false;
    }
    seen.add(key);
    return true;
  });

  if (invoices.length === 0) {
    await screenshot(page, `empty-b2b-${period}`);
    logger.warn(`No B2B invoices found for ${period} (may be nil / not filed).`);
  } else {
    logger.success(`Found ${invoices.length} B2B invoice(s) for ${period}`);
  }

  return invoices;
}

module.exports = {
  extractB2bInvoices,
  createNetworkCapture,
  openB2bSection,
};
