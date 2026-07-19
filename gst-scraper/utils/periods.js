/**
 * Generate inclusive monthly return periods between two MMYYYY strings.
 * Example: generatePeriods("052017", "072026") → ["052017", "062017", ..., "072026"]
 */
function generatePeriods(start, end) {
  if (!/^\d{6}$/.test(start) || !/^\d{6}$/.test(end)) {
    throw new Error(`Invalid period format. Expected MMYYYY, got start=${start} end=${end}`);
  }

  let month = Number(start.slice(0, 2));
  let year = Number(start.slice(2));
  const endMonth = Number(end.slice(0, 2));
  const endYear = Number(end.slice(2));

  if (month < 1 || month > 12 || endMonth < 1 || endMonth > 12) {
    throw new Error(`Invalid month in period range: ${start} → ${end}`);
  }

  const periods = [];

  while (year < endYear || (year === endYear && month <= endMonth)) {
    periods.push(`${String(month).padStart(2, "0")}${year}`);
    month += 1;
    if (month > 12) {
      month = 1;
      year += 1;
    }
  }

  return periods;
}

/**
 * Convert MMYYYY → human label e.g. "052017" → "May 2017"
 */
function formatPeriodLabel(period) {
  const month = Number(period.slice(0, 2));
  const year = period.slice(2);
  const names = [
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
  ];
  return `${names[month - 1]} ${year}`;
}

/**
 * GST financial year for a return period (April–March).
 * "052017" → "2017-18", "012018" → "2017-18"
 */
function getFinancialYear(period) {
  const month = Number(period.slice(0, 2));
  const year = Number(period.slice(2));

  if (month >= 4) {
    const next = String(year + 1).slice(-2);
    return `${year}-${next}`;
  }

  const prev = year - 1;
  const curr = String(year).slice(-2);
  return `${prev}-${curr}`;
}

/**
 * Calendar month name used by GST portal dropdowns.
 */
function getMonthName(period) {
  const month = Number(period.slice(0, 2));
  const names = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
  ];
  return names[month - 1];
}

/**
 * Quarter label for GST returns dashboard (Q1=Apr-Jun ... Q4=Jan-Mar).
 */
function getQuarter(period) {
  const month = Number(period.slice(0, 2));
  if (month >= 4 && month <= 6) {
    return "Quarter 1 (Apr - Jun)";
  }
  if (month >= 7 && month <= 9) {
    return "Quarter 2 (Jul - Sep)";
  }
  if (month >= 10 && month <= 12) {
    return "Quarter 3 (Oct - Dec)";
  }
  return "Quarter 4 (Jan - Mar)";
}

module.exports = {
  generatePeriods,
  formatPeriodLabel,
  getFinancialYear,
  getMonthName,
  getQuarter,
};
