#!/usr/bin/env python3
"""
PVR GST invoice ↔ bank reconciliation + GSTR-1 coverage check.

Recommended before emailing tenant:
  python main.py --verify-gstr1

This logs into the GST portal (CAPTCHA manual), pulls GSTR-1 B2B for
May 2017 → Jul 2026, compares against your audit sheet, and blocks email
if any filed PVR invoice is missing from the audit workbook.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys

from gst_reconciler.bank import load_bank_statement
from gst_reconciler.config import load_settings
from gst_reconciler.gap import compare_gstr1_vs_audit
from gst_reconciler.invoices import (
    load_invoices_from_audit,
    load_invoices_from_gstr1_json,
    merge_invoice_sources,
)
from gst_reconciler.logger import setup_logger
from gst_reconciler.reconcile import reconcile_invoices
from gst_reconciler.report import send_report_email, write_report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PVR GST ↔ bank reconciliation")
    parser.add_argument(
        "--verify-gstr1",
        action="store_true",
        help="Login to GST portal, fetch GSTR-1 B2B, gap-check vs audit before report/email",
    )
    parser.add_argument(
        "--fetch-portal",
        action="store_true",
        help="Alias for --verify-gstr1",
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="With --verify-gstr1: only last 24 months (faster smoke test)",
    )
    parser.add_argument(
        "--method",
        choices=["offline", "api"],
        default="offline",
        help="GSTR-1 fetch method (default: offline JSON download API)",
    )
    parser.add_argument(
        "--bank-file",
        type=str,
        default=None,
        help="Override BANK_FILE path",
    )
    parser.add_argument(
        "--no-email",
        action="store_true",
        help="Skip email even if SMTP is configured",
    )
    parser.add_argument(
        "--force-email",
        action="store_true",
        help="Email even if GSTR-1 gaps exist (not recommended)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.bank_file:
        os.environ["BANK_FILE"] = args.bank_file

    settings = load_settings()
    logger = setup_logger(settings.logs_dir)
    settings.output_dir.mkdir(parents=True, exist_ok=True)
    settings.downloads_dir.mkdir(parents=True, exist_ok=True)

    verify = args.verify_gstr1 or args.fetch_portal

    logger.info("=== PVR GST Reconciler ===")
    logger.info("Bank file : %s", settings.bank_file)
    logger.info("Period    : %s → %s", settings.start_period, settings.end_period)
    logger.info("Verify GSTR-1: %s", verify)

    if verify:
        if not settings.gst_username or "REPLACE" in settings.gst_username:
            logger.error("Set GST_USERNAME / GST_PASSWORD in .env for GSTR-1 verify")
            return 1
        from gst_reconciler.portal import run_gstr1_verify_fetch
        from gst_reconciler.periods import generate_periods, period_to_date
        import pandas as pd

        start = settings.start_period
        end = settings.end_period
        if args.quick:
            end_dt = period_to_date(settings.end_period)
            start_dt = end_dt - pd.DateOffset(months=23)
            start = f"{start_dt.month:02d}{start_dt.year}"
            logger.info("Quick mode: fetching %s → %s only", start, end)

        n = len(generate_periods(start, end))
        logger.info(
            "About to fetch %s return periods via %s (browser stays open)",
            n,
            args.method,
        )

        run_gstr1_verify_fetch(
            username=settings.gst_username,
            password=settings.gst_password,
            gstin=settings.gstin,
            start_period=start,
            end_period=end,
            downloads_dir=settings.downloads_dir,
            headless=settings.headless,
            method=args.method,
        )

    audit_invoices = load_invoices_from_audit(
        settings.bank_file,
        settings.invoice_sheet,
        settings.start_period,
        settings.end_period,
        pvr_pan=settings.pvr_pan,
    )

    gstr1_invoices = load_invoices_from_gstr1_json(
        settings.downloads_dir,
        settings.start_period,
        settings.end_period,
        pvr_pan=settings.pvr_pan,
    )

    gap = None
    if not gstr1_invoices.empty:
        gap = compare_gstr1_vs_audit(gstr1_invoices, audit_invoices)
        print("\n=== GSTR-1 coverage vs audit sheet ===")
        print(gap["coverage"].to_string(index=False))
        missing_n = len(gap["missing_from_audit"])
        if missing_n:
            print(
                f"\n⚠ {missing_n} PVR invoice(s) are in GSTR-1 but NOT in your audit sheet."
            )
            print("  See Excel sheet: 'Missing from Audit' — add these before emailing tenant.")
        else:
            print("\n✓ No GSTR-1 PVR invoices missing from audit sheet.")
    elif verify:
        logger.warning(
            "GSTR-1 fetch produced no PVR invoices. "
            "Portal API shape may have changed — check downloads/ JSON files."
        )

    # Prefer union for reconciliation so filed-but-missed bills still appear
    invoices = merge_invoice_sources(audit_invoices, gstr1_invoices)
    if invoices.empty:
        logger.error("No invoices found. Check audit sheet or run --verify-gstr1.")
        return 1

    bank = load_bank_statement(
        settings.bank_file,
        settings.bank_sheet,
        settings.start_period,
        settings.end_period,
        tenant_filter=settings.tenant_filter,
    )
    if bank.empty:
        logger.error("No bank credits found after filters.")
        return 1

    report = reconcile_invoices(
        invoices,
        bank,
        date_tolerance_days=settings.date_tolerance_days,
        amount_tolerance=settings.amount_tolerance,
    )

    out = write_report(report, settings.output_dir, gap=gap)

    sibling = settings.bank_file.parent / "pvr_reconciliation.xlsx"
    try:
        shutil.copy2(out, sibling)
        logger.info("Also copied report → %s", sibling)
    except Exception as exc:
        logger.warning("Could not copy report beside bank file: %s", exc)

    has_gaps = bool(gap and gap.get("has_gaps"))
    want_email = (
        not args.no_email
        and settings.smtp_host
        and settings.email_to
        and settings.smtp_user
        and settings.smtp_password
    )

    if want_email:
        if has_gaps and not args.force_email:
            logger.error(
                "Email BLOCKED: GSTR-1 has invoices missing from audit. "
                "Fix 'Missing from Audit' sheet, or pass --force-email."
            )
        else:
            send_report_email(
                out,
                host=settings.smtp_host,
                port=settings.smtp_port,
                user=settings.smtp_user,
                password=settings.smtp_password,
                email_to=settings.email_to,
                email_from=settings.email_from or settings.smtp_user,
            )

    print("\nDone.")
    print(f"  Invoices : {len(report)}")
    print(f"  Received : ₹{report['Amount Received'].sum():,.2f}")
    print(f"  Pending  : ₹{report['Pending Amount'].sum():,.2f}")
    print(f"  Report   : {out}")
    if has_gaps:
        print("  Status   : NOT ready to email tenant (GSTR-1 gaps)")
        return 2
    if gstr1_invoices.empty:
        print("  Status   : Run with --verify-gstr1 before emailing tenant")
    else:
        print("  Status   : GSTR-1 coverage OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
