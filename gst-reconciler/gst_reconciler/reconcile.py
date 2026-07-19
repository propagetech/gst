"""
Reconcile invoices ↔ bank credits.

PVR often pays:
  - Rent near month-start / ~7th
  - GST later, irregularly, sometimes lumped across months

Matching therefore splits rent vs GST and uses bank sheet hints:
  - Rent column → rent month
  - GST column → one or more GST months (incl. JulAugSep-2017 style)
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import pandas as pd

logger = logging.getLogger("gst_reconciler")


@dataclass
class MatchResult:
    amount_received: float
    remarks: str
    matched_refs: list[str]


def _amount_close(a: float, b: float, tol: float) -> bool:
    return abs(a - b) <= tol


def _period_key(dt: pd.Timestamp) -> tuple[int, int] | None:
    if pd.isna(dt):
        return None
    return (int(dt.year), int(dt.month))


def reconcile_invoices(
    invoices: pd.DataFrame,
    bank: pd.DataFrame,
    date_tolerance_days: int = 3,
    amount_tolerance: float = 2.0,
) -> pd.DataFrame:
    if invoices.empty:
        return pd.DataFrame(
            columns=[
                "NATURE",
                "Bill No",
                "Bill Date",
                "Month",
                "Invoice Amount",
                "Amount Received",
                "Pending Amount",
                "Remarks",
            ]
        )

    bank = bank.copy()
    if "remaining" not in bank.columns:
        bank["remaining"] = bank["credit"].astype(float)
    bank["used"] = False

    results = []
    for _, inv in invoices.sort_values(["month", "bill_no"]).iterrows():
        match = _match_one(inv, bank, date_tolerance_days, amount_tolerance)
        invoice_amount = float(inv["invoice_amount"])
        expected = float(inv.get("expected_bank") or 0)
        received = round(match.amount_received, 2)
        # Prefer "In Bank" expected amount for pending when present
        # (PVR often remits rent-after-10% + GST, not full invoice face value)
        baseline = expected if expected > 0 else invoice_amount
        pending = round(max(baseline - received, 0), 2)
        results.append(
            {
                "NATURE": inv["nature"],
                "Bill No": inv["bill_no"],
                "Bill Date": inv["bill_date"].strftime("%d-%m-%Y")
                if not pd.isna(inv["bill_date"])
                else "",
                "Month": inv["month_label"],
                "Invoice Amount": invoice_amount,
                "Amount Received": received,
                "Pending Amount": pending,
                "Remarks": match.remarks,
            }
        )

    report = pd.DataFrame(results)
    logger.info(
        "Reconciled %s invoices — %s with receipts, pending ₹%.2f",
        len(report),
        int((report["Amount Received"] > 0).sum()),
        report["Pending Amount"].sum(),
    )
    return report


def _match_one(
    inv: pd.Series,
    bank: pd.DataFrame,
    date_tol: int,
    amt_tol: float,
) -> MatchResult:
    bill_no = str(inv["bill_no"]).strip().upper()
    month = inv["month"]
    month_key = _period_key(month)
    inv_amount = float(inv["invoice_amount"] or 0)
    expected = float(inv.get("expected_bank") or 0)
    gst_due = float(inv.get("gst_amount") or 0)
    rent_due = float(inv.get("rent_after_10") or 0) or float(inv.get("rent") or 0)
    if rent_due <= 0 and inv_amount > gst_due:
        rent_due = inv_amount - gst_due

    remarks: list[str] = []
    refs: list[str] = []
    received = 0.0

    available = bank[bank["remaining"] > amt_tol]

    # 1) Explicit invoice number on bank row
    if "inv_number_hint" in bank.columns and bill_no:
        hint_mask = (
            available["inv_number_hint"]
            .astype(str)
            .str.upper()
            .str.contains(re.escape(bill_no), na=False)
        )
        hinted = available[hint_mask]
        if not hinted.empty:
            for idx in hinted.index.tolist():
                take = float(bank.at[idx, "remaining"])
                received += take
                refs.extend(_consume(bank, idx, take))
            return MatchResult(
                round(received, 2),
                f"Matched via bank Inv. Number ({len(refs)} txn)",
                refs,
            )

    if month_key is None:
        return MatchResult(0.0, "Invoice month missing", [])

    # 2) Rent via Rent-column month hint
    rent_got = 0.0
    for idx, row in available.iterrows():
        if bank.at[idx, "remaining"] <= amt_tol:
            continue
        if _period_key(row.get("rent_month")) != month_key:
            continue
        # Prefer rent/combined kinds
        take = float(bank.at[idx, "remaining"])
        # If combined (rent+gst in one credit), take rent portion first when possible
        if row.get("kind") == "combined" and gst_due > 0 and take > rent_due + amt_tol:
            take_rent = min(take, rent_due - rent_got) if rent_due > rent_got else 0
            if take_rent > amt_tol:
                rent_got += take_rent
                received += take_rent
                refs.extend(_consume(bank, idx, take_rent))
                remarks.append(f"Rent ₹{take_rent:.0f} from combined credit")
            continue
        take = min(take, max(rent_due - rent_got, take) if rent_due else take)
        rent_got += take
        received += take
        refs.extend(_consume(bank, idx, take))
        remarks.append(f"Rent ₹{take:.0f} (Rent-col month hint)")

    # 3) GST via GST-column month list (may be paid months later / lumped)
    gst_got = 0.0
    available = bank[bank["remaining"] > amt_tol]
    for idx, row in available.iterrows():
        if bank.at[idx, "remaining"] <= amt_tol:
            continue
        gst_months = row.get("gst_months") or []
        if not gst_months:
            continue
        keys = {_period_key(m) for m in gst_months}
        if month_key not in keys:
            continue

        # Lumped GST: split equally across listed months still needing GST
        n = max(len(keys), 1)
        share = float(bank.at[idx, "credit"]) / n
        # How much this invoice still needs
        need = max(gst_due - gst_got, 0)
        if need <= amt_tol and gst_due > 0:
            continue
        take = min(float(bank.at[idx, "remaining"]), share if gst_due else float(bank.at[idx, "remaining"]))
        if gst_due > 0:
            take = min(take, need if need > 0 else take)
        if take <= amt_tol:
            continue
        gst_got += take
        received += take
        refs.extend(_consume(bank, idx, take))
        note = str(row.get("gst_note") or "")[:40]
        remarks.append(f"GST ₹{take:.0f} (hint: {note})")

    # 4) Amount-based rent fallback (large credit near invoice month, ±20 days)
    available = bank[bank["remaining"] > amt_tol]
    if rent_due - rent_got > amt_tol:
        need = rent_due - rent_got
        best = None
        for idx, row in available.iterrows():
            if row.get("kind") == "gst":
                continue
            rem = float(bank.at[idx, "remaining"])
            if not _amount_close(rem, need, max(amt_tol, need * 0.05)) and rem < need - amt_tol:
                # allow larger combined credits
                if rem < need:
                    continue
            pay = row.get("match_date")
            if pd.isna(pay) or pd.isna(month):
                continue
            # rent usually within ~20 days of month start / invoice
            anchor = pd.Timestamp(month) + pd.Timedelta(days=6)
            delta = abs((pd.Timestamp(pay).normalize() - anchor.normalize()).days)
            if delta > max(date_tol, 20):
                continue
            score = (delta, abs(rem - need))
            if best is None or score < best[0]:
                best = (score, idx, min(rem, need if rem >= need - amt_tol else rem))
        if best:
            _, idx, take = best
            rent_got += take
            received += take
            refs.extend(_consume(bank, idx, take))
            remarks.append(f"Rent ₹{take:.0f} (amount/date fallback)")

    # 5) Amount-based GST fallback — GST timing is often RANDOM (up to 180 days later)
    available = bank[bank["remaining"] > amt_tol]
    if gst_due - gst_got > amt_tol:
        need = gst_due - gst_got
        candidates = []
        for idx, row in available.iterrows():
            # Only GST-tagged / gst-heuristic rows for irregular timing match
            if row.get("kind") not in {"gst", "combined"}:
                continue
            # Do not steal credits already tagged to other invoice months
            tagged = row.get("gst_months") or []
            if tagged:
                tagged_keys = {_period_key(m) for m in tagged}
                if month_key not in tagged_keys:
                    continue
            rem = float(bank.at[idx, "remaining"])
            if not (
                _amount_close(rem, need, max(amt_tol, 5))
                or _amount_close(rem, gst_due, max(amt_tol, 5))
            ):
                continue
            pay = row.get("match_date")
            if pd.isna(pay) or pd.isna(month):
                continue
            delta_days = (pd.Timestamp(pay).normalize() - pd.Timestamp(month).normalize()).days
            if delta_days < -15 or delta_days > 180:
                continue
            kind_penalty = 0 if row.get("kind") == "gst" else 5
            candidates.append((kind_penalty, abs(rem - need), abs(delta_days), idx, min(rem, need)))

        if candidates:
            candidates.sort()
            _, _, _, idx, take = candidates[0]
            gst_got += take
            received += take
            refs.extend(_consume(bank, idx, take))
            remarks.append(f"GST ₹{take:.0f} (paid separately / irregular timing)")

    # 6) If still short, pick up leftover same-month unhinted credits (not forced)
    available = bank[bank["remaining"] > amt_tol]
    target = expected if expected > 0 else inv_amount
    still_need = max(target - received, 0)
    if still_need > amt_tol:
        for idx, row in available.iterrows():
            pay = row.get("match_date")
            if pd.isna(pay) or pd.isna(month):
                continue
            if _period_key(pay) != month_key and _period_key(row.get("rent_month")) != month_key:
                continue
            take = min(float(bank.at[idx, "remaining"]), still_need)
            if take <= amt_tol:
                continue
            received += take
            still_need -= take
            refs.extend(_consume(bank, idx, take))
            remarks.append(f"Extra ₹{take:.0f} same calendar month")
            if still_need <= amt_tol:
                break

    if not remarks:
        return MatchResult(0.0, "Unpaid / no matching bank credit (rent or GST)", [])

    summary = (
        f"Rent got ₹{rent_got:.0f}/{rent_due:.0f}; "
        f"GST got ₹{gst_got:.0f}/{gst_due:.0f}. "
        + " | ".join(remarks)
    )
    return MatchResult(round(received, 2), summary, refs)


def _consume(bank: pd.DataFrame, idx, amount: float) -> list[str]:
    rem = float(bank.at[idx, "remaining"])
    take = min(rem, float(amount))
    bank.at[idx, "remaining"] = round(rem - take, 2)
    if bank.at[idx, "remaining"] <= 0.05:
        bank.at[idx, "used"] = True
        bank.at[idx, "remaining"] = 0.0
    row = bank.loc[idx]
    date = row["date"].strftime("%d-%m-%Y") if not pd.isna(row["date"]) else ""
    ref = str(row.get("ref") or "")
    suffix = f":{ref}" if ref and ref != "nan" else ""
    return [f"{date}:₹{take:.0f}{suffix}"]
