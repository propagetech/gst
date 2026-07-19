from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage
from pathlib import Path

import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill

logger = logging.getLogger("gst_reconciler")


def _style_header(ws) -> None:
    header_fill = PatternFill("solid", fgColor="1F4E79")
    header_font = Font(color="FFFFFF", bold=True)
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")


def write_report(
    report: pd.DataFrame,
    output_dir: Path,
    filename: str = "pvr_reconciliation.xlsx",
    gap: dict | None = None,
) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / filename

    summary_rows = {
        "Total Invoices (reconciled)": len(report),
        "Fully / Partially Received": int((report["Amount Received"] > 0).sum())
        if not report.empty
        else 0,
        "Unpaid": int((report["Amount Received"] <= 0).sum()) if not report.empty else 0,
        "Invoice Amount Total": round(report["Invoice Amount"].sum(), 2)
        if not report.empty
        else 0,
        "Amount Received Total": round(report["Amount Received"].sum(), 2)
        if not report.empty
        else 0,
        "Pending Total": round(report["Pending Amount"].sum(), 2)
        if not report.empty
        else 0,
    }
    if gap and "coverage" in gap and not gap["coverage"].empty:
        for col, val in gap["coverage"].iloc[0].items():
            summary_rows[str(col)] = val

    summary = pd.DataFrame([summary_rows])

    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        report.to_excel(writer, sheet_name="Reconciliation", index=False)
        summary.to_excel(writer, sheet_name="Summary", index=False)

        if gap:
            gap["coverage"].to_excel(writer, sheet_name="GSTR1 Coverage", index=False)
            gap["missing_from_audit"].to_excel(
                writer, sheet_name="Missing from Audit", index=False
            )
            gap["missing_from_gstr1"].to_excel(
                writer, sheet_name="Missing from GSTR1", index=False
            )
            gap["in_both"].to_excel(writer, sheet_name="Matched Bills", index=False)

        for name in writer.sheets:
            _style_header(writer.sheets[name])

        ws = writer.sheets["Reconciliation"]
        widths = {
            "A": 14,
            "B": 18,
            "C": 14,
            "D": 12,
            "E": 16,
            "F": 16,
            "G": 16,
            "H": 48,
        }
        for col, width in widths.items():
            ws.column_dimensions[col].width = width

    logger.info("Wrote report → %s", path)
    return path


def send_report_email(
    path: Path,
    *,
    host: str,
    port: int,
    user: str,
    password: str,
    email_to: str,
    email_from: str,
) -> None:
    msg = EmailMessage()
    msg["Subject"] = "PVR GST Invoice Reconciliation Report"
    msg["From"] = email_from
    msg["To"] = email_to
    msg.set_content(
        "Attached is the PVR invoice ↔ bank reconciliation report "
        "(verified against GSTR-1 where available).\n\n"
        f"File: {path.name}\n"
    )
    msg.add_attachment(
        path.read_bytes(),
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=path.name,
    )

    with smtplib.SMTP(host, port, timeout=60) as smtp:
        smtp.starttls()
        smtp.login(user, password)
        smtp.send_message(msg)

    logger.info("Emailed report to %s", email_to)
