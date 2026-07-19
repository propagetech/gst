from __future__ import annotations

import re
from datetime import datetime

import pandas as pd

MONTH_NAMES = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


def period_to_date(period: str) -> pd.Timestamp:
    """MMYYYY → first day of that month."""
    month = int(period[:2])
    year = int(period[2:])
    return pd.Timestamp(year=year, month=month, day=1)


def period_to_dashboard_labels(period: str) -> tuple[str, str, str]:
    """
    MMYYYY → (Financial Year, Quarter label, Period month name)
    matching GST Returns Dashboard dropdowns.
    FY runs Apr–Mar (e.g. Jul 2026 → 2026-27, Quarter 2, July).
    """
    month = int(period[:2])
    year = int(period[2:])
    if month >= 4:
        fy = f"{year}-{str(year + 1)[2:]}"
    else:
        fy = f"{year - 1}-{str(year)[2:]}"

    if month in (4, 5, 6):
        quarter = "Quarter 1 (Apr - Jun)"
    elif month in (7, 8, 9):
        quarter = "Quarter 2 (Jul - Sep)"
    elif month in (10, 11, 12):
        quarter = "Quarter 3 (Oct - Dec)"
    else:
        quarter = "Quarter 4 (Jan - Mar)"

    month_label = {
        1: "January",
        2: "February",
        3: "March",
        4: "April",
        5: "May",
        6: "June",
        7: "July",
        8: "August",
        9: "September",
        10: "October",
        11: "November",
        12: "December",
    }[month]
    return fy, quarter, month_label


def generate_periods(start: str, end: str) -> list[str]:
    """Inclusive MMYYYY list from start → end."""
    periods: list[str] = []
    cur = period_to_date(start)
    last = period_to_date(end)
    while cur <= last:
        periods.append(f"{cur.month:02d}{cur.year}")
        cur = (cur + pd.offsets.MonthBegin(1))
    return periods


def in_period_range(dt: pd.Timestamp, start: str, end: str) -> bool:
    if pd.isna(dt):
        return False
    return period_to_date(start) <= dt <= period_to_date(end) + pd.offsets.MonthEnd(0)


def parse_month_value(value) -> pd.Timestamp | pd.NaT:
    """
    Parse month values from the audit workbook:
    - datetime
    - '1-May-2025 to 31-May-2025'
    - 'May 2025' / 'May-2025'
    - '1st May 2025'
    """
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return pd.NaT
    if isinstance(value, datetime):
        return pd.Timestamp(value).replace(day=1)
    if isinstance(value, pd.Timestamp):
        if pd.isna(value):
            return pd.NaT
        return value.replace(day=1)

    text = str(value).strip()
    if not text or text.lower() == "nan":
        return pd.NaT

    # Already a date-like
    ts = pd.to_datetime(text, errors="coerce", dayfirst=True)
    if not pd.isna(ts):
        return ts.replace(day=1)

    # '1-May-2025 to 31-May-2025' → take start
    m = re.search(
        r"(\d{1,2})[- ]([A-Za-z]{3,9})[- ](\d{4})\s+to\s+",
        text,
        flags=re.I,
    )
    if m:
        day, mon, year = m.groups()
        mon_num = MONTH_NAMES.get(mon.lower())
        if mon_num:
            return pd.Timestamp(year=int(year), month=mon_num, day=1)

    # '1st May 2025' / '2st Nov 2025'
    m = re.search(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\s+(\d{4})", text, flags=re.I)
    if m:
        _, mon, year = m.groups()
        mon_num = MONTH_NAMES.get(mon.lower())
        if mon_num:
            return pd.Timestamp(year=int(year), month=mon_num, day=1)

    # 'May-2025' / 'May 2025'
    m = re.search(r"([A-Za-z]{3,9})[- ](\d{4})", text)
    if m:
        mon, year = m.groups()
        mon_num = MONTH_NAMES.get(mon.lower())
        if mon_num:
            return pd.Timestamp(year=int(year), month=mon_num, day=1)

    return pd.NaT


def format_month_label(dt: pd.Timestamp) -> str:
    if pd.isna(dt):
        return ""
    return dt.strftime("%b %Y")


def parse_gst_month_list(value) -> list[pd.Timestamp]:
    """
    Parse bank 'GST' column hints into one or more months.
    Examples:
      datetime(2017,10,1) → [Oct 2017]
      'JulAugSep-2017' → [Jul, Aug, Sep 2017]
      'AprMay-2018' → [Apr, May 2018]
      'Oct-2018JanFebMar-2019' → [Oct 2018, Jan/Feb/Mar 2019]
      'NovDec-2018' → [Nov, Dec 2018]
    """
    single = parse_month_value(value)
    if not pd.isna(single) and not isinstance(value, str):
        return [single]

    if value is None or (isinstance(value, float) and pd.isna(value)):
        return []

    text = str(value).strip()
    if not text or text.lower() == "nan":
        return []

    # Pure single month string / date
    if not pd.isna(single) and re.fullmatch(
        r"(\d{1,2}[-/])?[A-Za-z]{3,9}[-/ ]?\d{2,4}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}",
        text,
    ):
        return [single]

    months: list[pd.Timestamp] = []
    # Tokens like Oct-2018, Jan, Feb, Mar-2019, JulAugSep-2017
    # Strategy: find Year anchors and month-name clusters before them
    mon_pat = "|".join(sorted(MONTH_NAMES.keys(), key=len, reverse=True))

    # Split on year boundaries: e.g. Oct-2018JanFebMar-2019
    parts = re.split(r"(?<=\d{4})", text)
    parts = [p for p in parts if p]
    if len(parts) <= 1:
        parts = [text]

    for part in parts:
        years = re.findall(r"(20\d{2}|19\d{2})", part)
        year = int(years[-1]) if years else None
        if year is None:
            # try trailing -17 style
            y2 = re.search(r"-(\d{2})$", part)
            if y2:
                year = 2000 + int(y2.group(1))
        if year is None:
            continue

        # Collect month names in order of appearance
        found = []
        for m in re.finditer(rf"({mon_pat})", part, flags=re.I):
            found.append(MONTH_NAMES[m.group(1).lower()])
        for mon in found:
            months.append(pd.Timestamp(year=year, month=mon, day=1))

    # Deduplicate preserve order
    seen = set()
    unique: list[pd.Timestamp] = []
    for m in months:
        key = (m.year, m.month)
        if key not in seen:
            seen.add(key)
            unique.append(m)

    if unique:
        return unique

    if not pd.isna(single):
        return [single]
    return []


def to_amount(value) -> float:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace(",", "").replace("₹", "").strip()
    try:
        return float(text)
    except ValueError:
        return 0.0
