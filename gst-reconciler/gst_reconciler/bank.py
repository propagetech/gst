from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

from .periods import (
    format_month_label,
    in_period_range,
    parse_gst_month_list,
    parse_month_value,
    to_amount,
)

logger = logging.getLogger("gst_reconciler")


def load_bank_statement(
    path: Path,
    sheet: str,
    start_period: str,
    end_period: str,
    tenant_filter: str = "PVR",
) -> pd.DataFrame:
    """Load Bank Stmt sheet and normalize credit rows."""
    if not path.exists():
        raise FileNotFoundError(f"Bank file not found: {path}")

    raw = pd.read_excel(path, sheet_name=sheet)
    logger.info("Loaded bank sheet '%s' → %s rows from %s", sheet, len(raw), path)

    rows = []
    for _, raw_row in raw.iterrows():
        credit = to_amount(raw_row.get("Deposit Amt.", 0))
        if credit <= 0:
            continue

        tenant = str(raw_row.get("Tenent", raw_row.get("Tenant", "")) or "")
        narration = str(raw_row.get("Narration", "") or "")
        if tenant_filter.upper() not in tenant.upper() and tenant_filter.upper() not in narration.upper():
            continue

        date = pd.to_datetime(raw_row.get("Date"), errors="coerce")
        if not in_period_range(date, start_period, end_period):
            continue

        rent_month = parse_month_value(raw_row.get("Rent"))
        gst_months = parse_gst_month_list(raw_row.get("GST"))
        gst_note = raw_row.get("GST", "")

        # Classify payment kind from columns / amount heuristics
        has_rent_hint = not pd.isna(rent_month)
        has_gst_hint = bool(gst_months) or (
            gst_note is not None and str(gst_note).strip() not in {"", "nan", "NaN"}
        )
        if has_rent_hint and has_gst_hint:
            kind = "combined"
        elif has_gst_hint and not has_rent_hint:
            kind = "gst"
        elif has_rent_hint and not has_gst_hint:
            kind = "rent"
        else:
            # Heuristic: smaller credits are usually GST installments
            kind = "gst" if credit < 10000 else "rent"

        rows.append(
            {
                "date": date,
                "value_date": pd.to_datetime(raw_row.get("Value Dt"), errors="coerce"),
                "narration": narration,
                "ref": raw_row.get("Chq./Ref.No.", ""),
                "debit": to_amount(raw_row.get("Withdrawal Amt.", 0)),
                "credit": credit,
                "remaining": credit,
                "rent_month": rent_month,
                "gst_months": gst_months,
                "gst_note": gst_note,
                "kind": kind,
                "tenant": tenant,
                "inv_number_hint": raw_row.get("Inv. Number", ""),
                "inv_month_hint": raw_row.get("Inv. Month", ""),
            }
        )

    df = pd.DataFrame(rows)
    if df.empty:
        logger.warning("No bank credits after filters")
        return df

    df["match_date"] = df["value_date"].fillna(df["date"])
    df["month_label"] = df["rent_month"].map(format_month_label)
    df["used"] = False
    df = df.sort_values("date").reset_index(drop=True)

    logger.info(
        "Bank credits: %s (₹%.2f) — rent=%s gst=%s combined=%s unknown_kind_as_heuristic",
        len(df),
        df["credit"].sum(),
        int((df["kind"] == "rent").sum()),
        int((df["kind"] == "gst").sum()),
        int((df["kind"] == "combined").sum()),
    )
    return df
