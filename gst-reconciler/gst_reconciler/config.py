from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name, default)
    if value is None:
        return None
    value = value.strip()
    return value or default


@dataclass(frozen=True)
class Settings:
    gst_username: str
    gst_password: str
    gstin: str
    bank_file: Path
    bank_sheet: str
    invoice_sheet: str
    start_period: str
    end_period: str
    date_tolerance_days: int
    amount_tolerance: float
    tenant_filter: str
    pvr_pan: str
    headless: bool
    smtp_host: str | None
    smtp_port: int
    smtp_user: str | None
    smtp_password: str | None
    email_to: str | None
    email_from: str | None
    output_dir: Path
    downloads_dir: Path
    logs_dir: Path


def load_settings() -> Settings:
    bank = _env("BANK_FILE", str(ROOT.parent / "PVR Audit.xlsx"))
    return Settings(
        gst_username=_env("GST_USERNAME", "") or "",
        gst_password=_env("GST_PASSWORD", "") or "",
        gstin=_env("GSTIN", "29ALNPV8646F1Z8") or "29ALNPV8646F1Z8",
        bank_file=Path(bank).expanduser(),
        bank_sheet=_env("BANK_SHEET", "Bank Stmt") or "Bank Stmt",
        invoice_sheet=_env("INVOICE_SHEET", "GST Invoice Sent") or "GST Invoice Sent",
        start_period=_env("START_PERIOD", "052017") or "052017",
        end_period=_env("END_PERIOD", "072026") or "072026",
        date_tolerance_days=int(_env("DATE_TOLERANCE_DAYS", "3") or "3"),
        amount_tolerance=float(_env("AMOUNT_TOLERANCE", "1.0") or "1.0"),
        tenant_filter=(_env("TENANT_FILTER", "PVR") or "PVR").upper(),
        pvr_pan=(_env("PVR_PAN", "AAACP4526D") or "AAACP4526D").upper(),
        headless=(_env("HEADLESS", "false") or "false").lower() == "true",
        smtp_host=_env("SMTP_HOST"),
        smtp_port=int(_env("SMTP_PORT", "587") or "587"),
        smtp_user=_env("SMTP_USER"),
        smtp_password=_env("SMTP_PASSWORD"),
        email_to=_env("EMAIL_TO"),
        email_from=_env("EMAIL_FROM"),
        output_dir=ROOT / "output",
        downloads_dir=ROOT / "downloads",
        logs_dir=ROOT / "logs",
    )
