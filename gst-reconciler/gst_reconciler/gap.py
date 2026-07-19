"""Compare GSTR-1 filed B2B (PVR) vs local audit invoice sheet."""

from __future__ import annotations

import logging
import re

import pandas as pd

logger = logging.getLogger("gst_reconciler")


def _norm_bill(value: str) -> str:
    text = str(value or "").strip().upper()
    text = re.sub(r"\s+", "", text)
    return text


def compare_gstr1_vs_audit(
    gstr1: pd.DataFrame,
    audit: pd.DataFrame,
) -> dict[str, pd.DataFrame]:
    """
    Returns:
      in_both, missing_from_audit (in GSTR-1 but not audit),
      missing_from_gstr1 (in audit but not GSTR-1), coverage summary
    """
    g = gstr1.copy() if gstr1 is not None else pd.DataFrame()
    a = audit.copy() if audit is not None else pd.DataFrame()

    if not g.empty:
        g["bill_key"] = g["bill_no"].map(_norm_bill)
    if not a.empty:
        a["bill_key"] = a["bill_no"].map(_norm_bill)

    g_keys = set(g["bill_key"]) if not g.empty else set()
    a_keys = set(a["bill_key"]) if not a.empty else set()

    both_keys = g_keys & a_keys
    only_gstr1 = g_keys - a_keys
    only_audit = a_keys - g_keys

    in_both = g[g["bill_key"].isin(both_keys)].copy() if not g.empty else pd.DataFrame()
    missing_from_audit = (
        g[g["bill_key"].isin(only_gstr1)].copy() if not g.empty else pd.DataFrame()
    )
    missing_from_gstr1 = (
        a[a["bill_key"].isin(only_audit)].copy() if not a.empty else pd.DataFrame()
    )

    def _view(df: pd.DataFrame) -> pd.DataFrame:
        if df.empty:
            return pd.DataFrame(
                columns=[
                    "Bill No",
                    "Bill Date",
                    "Month",
                    "Invoice Amount",
                    "CTIN",
                    "Party",
                    "Source",
                ]
            )
        return pd.DataFrame(
            {
                "Bill No": df["bill_no"],
                "Bill Date": df["bill_date"].map(
                    lambda d: d.strftime("%d-%m-%Y") if not pd.isna(d) else ""
                ),
                "Month": df.get("month_label", ""),
                "Invoice Amount": df["invoice_amount"],
                "CTIN": df.get("ctin", ""),
                "Party": df.get("party_name", ""),
                "Source": df.get("source", ""),
            }
        )

    coverage = pd.DataFrame(
        [
            {
                "GSTR-1 PVR invoices": len(g_keys),
                "Audit sheet invoices": len(a_keys),
                "Matched (both)": len(both_keys),
                "In GSTR-1 but MISSING from audit": len(only_gstr1),
                "In audit but MISSING from GSTR-1": len(only_audit),
                "Ready to email tenant?": "NO — fix gaps first"
                if only_gstr1
                else "YES — GSTR-1 fully covered in audit",
            }
        ]
    )

    logger.info(
        "GSTR-1 coverage: gstr1=%s audit=%s both=%s missing_audit=%s missing_gstr1=%s",
        len(g_keys),
        len(a_keys),
        len(both_keys),
        len(only_gstr1),
        len(only_audit),
    )

    return {
        "coverage": coverage,
        "in_both": _view(in_both),
        "missing_from_audit": _view(missing_from_audit),
        "missing_from_gstr1": _view(missing_from_gstr1),
        "has_gaps": bool(only_gstr1),
    }
