# GST / PVR Reconciler

Reconciles **PVR invoices** with **bank credits** and writes:

`NATURE | Bill No | Bill Date | Month | Invoice Amount | Amount Received | Pending Amount | Remarks`

## Why this approach

The GST portal UI scraper was too brittle. Your `PVR Audit.xlsx` already has:

| Sheet | Use |
|---|---|
| `GST Invoice Sent` | Invoices raised to PVR |
| `Bank Stmt` | PVR deposits (credits) |

This tool reconciles those offline (fast, reliable). Portal download is **optional**.

## Setup

```bash
cd gst-reconciler
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
# only needed for --fetch-portal:
playwright install chromium
cp .env.example .env
```

Edit `.env` if needed. Defaults already point at:

`/Users/chetan/Downloads/jeevitha/gst/PVR Audit.xlsx`

Period: **May 2017 → Jul 2026**.

## Run before emailing tenant (GSTR-1 check)

```bash
source ../.venv/bin/activate   # or: source .venv/bin/activate
python main.py --verify-gstr1
```

What this does:

1. Opens GST portal → you solve CAPTCHA  
2. Captures session `AuthToken`  
3. Pulls **GSTR-1 B2B** for May 2017 → Jul 2026 (PVR only)  
4. Compares vs `GST Invoice Sent` sheet  
5. Writes Excel with extra sheets:
   - **GSTR1 Coverage**
   - **Missing from Audit** ← filed on portal but not in your workbook  
   - **Missing from GSTR1** ← in workbook but not filed  
   - **Matched Bills**
6. **Blocks email** if anything is missing from audit (unless `--force-email`)

Offline reconcile only (no portal):

```bash
python main.py
```

## Matching rules

1. Bank `Inv. Number` hint (if filled)
2. Amount match (invoice total or “In Bank”) ± ₹1, date ± 3 days (also ~7th rent cycle)
3. Same calendar month — sum PVR credits
4. Loose fuzzy (±45 days, amount within 25%)

## Email (optional)

Set in `.env`: `SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD`, `EMAIL_TO`.
