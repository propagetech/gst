from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import pandas as pd

from .periods import format_month_label, in_period_range, parse_month_value, to_amount

logger = logging.getLogger("gst_reconciler")

PVR_PAN = "AAACP4526D"


def _nature_from_row(row: pd.Series) -> str:
    text = " ".join(
        str(row.get(c, "") or "")
        for c in ("Vendor Name", "Invoice Number", "Rent for the Month of", "GST")
    ).upper()
    if "REVENUE" in text or "SHARE" in text or "RS-" in text:
        return "Revenue Share"
    return "Rent"


def load_invoices_from_audit(
    path: Path,
    sheet: str,
    start_period: str,
    end_period: str,
    pvr_pan: str = PVR_PAN,
) -> pd.DataFrame:
    """Load 'GST Invoice Sent' sheet from PVR Audit.xlsx."""
    if not path.exists():
        raise FileNotFoundError(f"Invoice file not found: {path}")

    raw = pd.read_excel(path, sheet_name=sheet)
    logger.info("Loaded invoice sheet '%s' → %s rows", sheet, len(raw))

    rows = []
    for _, row in raw.iterrows():
        ctin = str(row.get("GST #", "") or "").strip().upper()
        if pvr_pan and pvr_pan not in ctin and "PVR" not in str(row.get("Vendor Name", "")).upper():
            continue

        month = parse_month_value(row.get("Month"))
        if pd.isna(month):
            month = parse_month_value(row.get("Invoice Date"))
        if pd.isna(month):
            continue
        if not in_period_range(month, start_period, end_period):
            continue

        invoice_amount = to_amount(row.get("Total with 18% GST"))
        if invoice_amount <= 0:
            invoice_amount = to_amount(row.get("Invoice Value"))
        expected_bank = to_amount(row.get("In Bank"))
        bill_date = parse_month_value(row.get("Invoice Date"))
        if pd.isna(bill_date):
            bill_date = month

        bill_no = str(row.get("Invoice Number", "") or "").strip()
        if not bill_no:
            continue

        rent = to_amount(row.get("Rent"))
        cgst = to_amount(row.get("ADD CGST 9%"))
        sgst = to_amount(row.get("ADD SGST 9%"))
        gst_amount = round(cgst + sgst, 2)
        rent_after_10 = to_amount(row.get("Rent after 10%"))

        rows.append(
            {
                "nature": _nature_from_row(row),
                "bill_no": bill_no,
                "bill_date": bill_date,
                "month": month,
                "month_label": format_month_label(month),
                "invoice_amount": round(invoice_amount, 2),
                "expected_bank": round(expected_bank, 2) if expected_bank else 0.0,
                "rent": rent,
                "rent_after_10": rent_after_10,
                "cgst": cgst,
                "sgst": sgst,
                "gst_amount": gst_amount,
                "ctin": ctin,
                "party_name": str(row.get("Vendor Name", "") or ""),
                "source": "audit_xlsx",
            }
        )

    df = pd.DataFrame(rows)
    if df.empty:
        logger.warning("No invoices parsed from audit sheet '%s'", sheet)
    else:
        logger.info(
            "Parsed %s invoices (%s → %s)",
            len(df),
            df["month"].min().date(),
            df["month"].max().date(),
        )
    return df


def load_invoices_from_gstr1_json(
    downloads_dir: Path,
    start_period: str,
    end_period: str,
    pvr_pan: str = PVR_PAN,
) -> pd.DataFrame:
    """Parse GSTR-1 JSON under downloads/ (per-period or combined gstr1_b2b_all.json)."""
    files = list(downloads_dir.glob("**/*.json"))
    if not files:
        return pd.DataFrame()

    rows = []

    def consume_payload(payload: dict, source_name: str) -> None:
        if not isinstance(payload, dict):
            return
        # Combined file: { "052017": { "b2b": [...] }, ... }
        if "b2b" not in payload and any(
            isinstance(v, dict) and ("b2b" in v or "data" in v) for v in payload.values()
        ):
            for period_key, period_data in payload.items():
                if isinstance(period_data, dict):
                    consume_payload(period_data, f"{source_name}:{period_key}")
            return

        data = payload.get("data", payload)
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception:
                return
        if not isinstance(data, dict):
            return

        for party in data.get("b2b", []) or []:
            ctin = str(party.get("ctin", "")).upper()
            if pvr_pan and pvr_pan not in ctin:
                continue
            party_name = party.get("cname") or party.get("trade_name") or ""
            for inv in party.get("inv", []) or []:
                bill_no = str(inv.get("inum", "")).strip()
                bill_date = pd.to_datetime(inv.get("idt"), dayfirst=True, errors="coerce")
                amount = to_amount(inv.get("val"))
                if not bill_no or pd.isna(bill_date):
                    continue
                month = bill_date.replace(day=1)
                if not in_period_range(month, start_period, end_period):
                    continue
                rows.append(
                    {
                        "nature": "Rent",
                        "bill_no": bill_no,
                        "bill_date": bill_date,
                        "month": month,
                        "month_label": format_month_label(month),
                        "invoice_amount": round(amount, 2),
                        "expected_bank": 0.0,
                        "rent": 0.0,
                        "rent_after_10": 0.0,
                        "cgst": 0.0,
                        "sgst": 0.0,
                        "gst_amount": 0.0,
                        "ctin": ctin,
                        "party_name": party_name,
                        "source": source_name,
                    }
                )

    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Skip %s: %s", path.name, exc)
            continue
        consume_payload(data if isinstance(data, dict) else {}, path.name)

    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.drop_duplicates(subset=["bill_no"], keep="first")
        logger.info("Parsed %s PVR B2B invoices from GSTR-1 JSON", len(df))
    return df


def merge_invoice_sources(primary: pd.DataFrame, extra: pd.DataFrame) -> pd.DataFrame:
    """Prefer audit sheet rows; append portal/JSON bills not already present."""
    if primary is None or primary.empty:
        return extra.copy() if extra is not None else pd.DataFrame()
    if extra is None or extra.empty:
        return primary.copy()

    existing = set(primary["bill_no"].astype(str).str.upper())
    add = extra[~extra["bill_no"].astype(str).str.upper().isin(existing)]
    merged = pd.concat([primary, add], ignore_index=True)
    logger.info("Merged invoices: %s total (%s new from portal/JSON)", len(merged), len(add))
    return merged
