const fs = require("fs");
const path = require("path");
const ExcelJS = require("exceljs");
const { formatPeriodLabel } = require("./periods");

const OUTPUT_DIR = path.join(__dirname, "..", "output");

function ensureOutputDir() {
  if (!fs.existsSync(OUTPUT_DIR)) {
    fs.mkdirSync(OUTPUT_DIR, { recursive: true });
  }
}

function styleHeader(row) {
  row.eachCell((cell) => {
    cell.font = { bold: true, color: { argb: "FFFFFFFF" } };
    cell.fill = {
      type: "pattern",
      pattern: "solid",
      fgColor: { argb: "FF1F4E79" },
    };
    cell.alignment = { vertical: "middle", horizontal: "center" };
  });
}

function autoFit(worksheet) {
  worksheet.columns.forEach((column) => {
    let max = 12;
    column.eachCell({ includeEmpty: true }, (cell) => {
      const length = cell.value == null ? 0 : String(cell.value).length;
      if (length > max) {
        max = Math.min(length + 2, 48);
      }
    });
    column.width = max;
  });
}

function panFromGstin(gstin) {
  if (!gstin || String(gstin).length < 12) {
    return "";
  }
  return String(gstin).slice(2, 12).toUpperCase();
}

function matchesTenant(invoice, tenantFilter) {
  const filter = String(tenantFilter || "PVR").toUpperCase();
  const name = String(invoice.partyName || "").toUpperCase();
  const ctin = String(invoice.ctin || "").toUpperCase();
  const pan = panFromGstin(ctin);

  if (name.includes(filter)) {
    return true;
  }

  // PVR INOX common PAN across state GSTINs
  if (filter.includes("PVR") && pan === "AAACP4526D") {
    return true;
  }

  if (filter.includes("INOX") && (pan === "AAACP4526D" || name.includes("INOX"))) {
    return true;
  }

  return false;
}

function buildMonthSummary(allInvoices, tenantFilter) {
  const byMonth = new Map();

  for (const row of allInvoices) {
    const key = row.retPeriod;
    if (!byMonth.has(key)) {
      byMonth.set(key, {
        Month: row.month || formatPeriodLabel(key),
        "Return Period": key,
        "Total Invoices": 0,
        "Total Invoice Amount": 0,
        "PVR INOX Invoices": 0,
        "PVR INOX Amount": 0,
      });
    }

    const summary = byMonth.get(key);
    summary["Total Invoices"] += 1;
    summary["Total Invoice Amount"] += Number(row.invoiceAmount) || 0;

    if (matchesTenant(row, tenantFilter)) {
      summary["PVR INOX Invoices"] += 1;
      summary["PVR INOX Amount"] += Number(row.invoiceAmount) || 0;
    }
  }

  return [...byMonth.values()]
    .sort((a, b) =>
      String(a["Return Period"]).localeCompare(String(b["Return Period"]))
    )
    .map((row) => ({
      ...row,
      "Total Invoice Amount": Number(row["Total Invoice Amount"].toFixed(2)),
      "PVR INOX Amount": Number(row["PVR INOX Amount"].toFixed(2)),
    }));
}

/**
 * Write Excel workbook with 3 sheets:
 * 1. All Invoices
 * 2. PVR INOX (filtered)
 * 3. Month-wise Summary
 */
async function writeExcel(allInvoices, tenantFilter = "PVR") {
  ensureOutputDir();

  const workbook = new ExcelJS.Workbook();
  workbook.creator = "gst-scraper";
  workbook.created = new Date();

  const pvrInvoices = allInvoices.filter((row) =>
    matchesTenant(row, tenantFilter)
  );
  const monthSummary = buildMonthSummary(allInvoices, tenantFilter);

  const allSheet = workbook.addWorksheet("All Invoices");
  allSheet.columns = [
    { header: "Nature", key: "nature", width: 10 },
    { header: "Month", key: "month", width: 14 },
    { header: "Return Period", key: "retPeriod", width: 14 },
    { header: "Bill No", key: "billNo", width: 18 },
    { header: "Bill Date", key: "billDate", width: 14 },
    { header: "Party Name", key: "partyName", width: 28 },
    { header: "CTIN", key: "ctin", width: 18 },
    { header: "Invoice Amount", key: "invoiceAmount", width: 16 },
    { header: "Taxable Value", key: "taxableValue", width: 14 },
    { header: "Place of Supply", key: "placeOfSupply", width: 14 },
    { header: "Invoice Type", key: "invoiceType", width: 12 },
  ];
  styleHeader(allSheet.getRow(1));

  for (const row of allInvoices) {
    allSheet.addRow(row);
  }
  autoFit(allSheet);

  const pvrSheet = workbook.addWorksheet("PVR INOX");
  pvrSheet.columns = [
    { header: "Nature", key: "Nature", width: 10 },
    { header: "Bill No", key: "Bill No", width: 18 },
    { header: "Bill Date", key: "Bill Date", width: 14 },
    { header: "Month", key: "Month", width: 14 },
    { header: "Invoice Amount", key: "Invoice Amount", width: 16 },
    { header: "Amount Received", key: "Amount Received", width: 16 },
    { header: "Pending Amount", key: "Pending Amount", width: 16 },
    { header: "Remarks", key: "Remarks", width: 24 },
    { header: "CTIN", key: "CTIN", width: 18 },
    { header: "Party Name", key: "Party Name", width: 28 },
  ];
  styleHeader(pvrSheet.getRow(1));

  for (const row of pvrInvoices) {
    pvrSheet.addRow({
      Nature: row.nature,
      "Bill No": row.billNo,
      "Bill Date": row.billDate,
      Month: row.month,
      "Invoice Amount": row.invoiceAmount,
      "Amount Received": "",
      "Pending Amount": row.invoiceAmount,
      Remarks: "",
      CTIN: row.ctin,
      "Party Name": row.partyName,
    });
  }
  autoFit(pvrSheet);

  const summarySheet = workbook.addWorksheet("Month-wise Summary");
  summarySheet.columns = [
    { header: "Month", key: "Month", width: 14 },
    { header: "Return Period", key: "Return Period", width: 14 },
    { header: "Total Invoices", key: "Total Invoices", width: 14 },
    { header: "Total Invoice Amount", key: "Total Invoice Amount", width: 20 },
    { header: "PVR INOX Invoices", key: "PVR INOX Invoices", width: 18 },
    { header: "PVR INOX Amount", key: "PVR INOX Amount", width: 16 },
  ];
  styleHeader(summarySheet.getRow(1));

  for (const row of monthSummary) {
    summarySheet.addRow(row);
  }
  autoFit(summarySheet);

  const outputPath = path.join(OUTPUT_DIR, "gst_invoices.xlsx");
  await workbook.xlsx.writeFile(outputPath);

  return {
    outputPath,
    total: allInvoices.length,
    pvrCount: pvrInvoices.length,
  };
}

module.exports = {
  writeExcel,
  matchesTenant,
  buildMonthSummary,
};
