"""
Fetch GSTR-1 via GST portal session.

Keeps the Playwright browser open (cookies stay valid) and calls portal APIs
through context.request — transferring cookies to `requests` was unreliable.

Primary: GSTR-1 offline JSON generate/poll/download (proven portal API).
Secondary: header-style B2B GET probes + network sniff while opening GSTR-1.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import time
import zipfile
from pathlib import Path

from .periods import generate_periods

logger = logging.getLogger("gst_reconciler")


def _api_headers(auth_token: str, gstin: str, username: str, period: str, referer: str) -> dict:
    state_cd = (gstin or "29")[:2]
    return {
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
        "AuthToken": auth_token or "",
        "authtoken": auth_token or "",
        "auth-token": auth_token or "",
        "gstin": gstin,
        "ret_period": period,
        "rtn_prd": period,
        "username": username,
        "state-cd": state_cd,
        "Referer": referer,
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        ),
    }


def _extract_b2b_payload(data) -> dict | None:
    """Normalize various portal JSON envelopes into {b2b: [...]}."""
    if data is None:
        return None
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError:
            return None
    if not isinstance(data, dict):
        return None
    if "b2b" in data:
        return {"b2b": data.get("b2b") or []}
    inner = data.get("data")
    if isinstance(inner, dict) and "b2b" in inner:
        return {"b2b": inner.get("b2b") or []}
    if isinstance(inner, str):
        try:
            parsed = json.loads(inner)
            if isinstance(parsed, dict) and "b2b" in parsed:
                return {"b2b": parsed.get("b2b") or []}
        except json.JSONDecodeError:
            pass
    # Explicit empty / no records
    blob = json.dumps(data).lower()
    if "no data" in blob or "no records" in blob or "ret13509" in blob:
        return {"b2b": []}
    return None


async def _dismiss_modals(page) -> None:
    for text in ["REMIND ME LATER", "Remind me later", "OK", "CLOSE", "Close"]:
        loc = page.get_by_text(text, exact=False)
        if await loc.count():
            try:
                await loc.first.click(timeout=1500)
                await page.wait_for_timeout(500)
            except Exception:
                pass


async def _goto_returns_dashboard(page) -> None:
    """Land on Returns Dashboard via direct URL (nav text clicks hit hidden links)."""
    await _dismiss_modals(page)
    try:
        await page.goto(
            "https://return.gst.gov.in/returns/auth/dashboard",
            wait_until="domcontentloaded",
            timeout=60000,
        )
        await page.wait_for_timeout(1500)
        await _dismiss_modals(page)
        if "accessdenied" not in page.url.lower():
            return
    except Exception as exc:
        logger.warning("Direct dashboard goto failed: %s", exc)

    for label in ["RETURN DASHBOARD", "Return Dashboard"]:
        loc = page.get_by_role("button", name=label)
        if await loc.count() and await loc.first.is_visible():
            try:
                await loc.first.click(timeout=5000)
                await page.wait_for_timeout(2000)
                return
            except Exception:
                pass
    await page.goto(
        "https://return.gst.gov.in/returns/auth/dashboard",
        wait_until="domcontentloaded",
    )
    await page.wait_for_timeout(2000)


# Returns Dashboard form XPaths (user-verified). Search is div[4], not div[3].
_XP_FY = "/html/body/div[2]/div[2]/div/div[2]/div[2]/form/div/div[1]/select"
_XP_QUARTER = "/html/body/div[2]/div[2]/div/div[2]/div[2]/form/div/div[2]/select"
_XP_PERIOD = "/html/body/div[2]/div[2]/div/div[2]/div[2]/form/div/div[3]/select"
_XP_SEARCH = "/html/body/div[2]/div[2]/div/div[2]/div[2]/form/div/div[4]/button"

# GSTR-1 tile (user-verified on Filed month)
_XP_GSTR1_DOWNLOAD = (
    "/html/body/div[2]/div[2]/div/div[2]/div[4]/div[3]/div[1]/div[1]"
    "/div/div/div/div[2]/button"
)
_XP_GSTR1_VIEW = (
    "/html/body/div[2]/div[2]/div/div[2]/div[4]/div[3]/div[1]/div[1]"
    "/div/div/div/div[1]/button"
)
# Offline download page
_XP_GENERATE_JSON = (
    "/html/body/div[2]/div[2]/div/div[2]/div[1]/div[2]/div[4]/div/button"
)


async def _select_period_on_dashboard(page, period: str) -> bool:
    """
    Set Financial Year / Quarter / Period and click SEARCH on Returns Dashboard.
    This sets portal filing context before offline/API calls.
    """
    from .periods import period_to_dashboard_labels

    fy, quarter, month_name = period_to_dashboard_labels(period)
    try:
        if "dashboard" not in page.url.lower():
            await page.goto(
                "https://return.gst.gov.in/returns/auth/dashboard",
                wait_until="domcontentloaded",
            )
            await page.wait_for_timeout(1500)

        fy_sel = page.locator(f"xpath={_XP_FY}")
        q_sel = page.locator(f"xpath={_XP_QUARTER}")
        p_sel = page.locator(f"xpath={_XP_PERIOD}")
        search_btn = page.locator(f"xpath={_XP_SEARCH}")

        if not await fy_sel.count():
            # Fallback: first three selects in the File Returns form
            fy_sel = page.locator("form select").nth(0)
            q_sel = page.locator("form select").nth(1)
            p_sel = page.locator("form select").nth(2)
            search_btn = page.get_by_role("button", name=re.compile(r"SEARCH", re.I))

        await fy_sel.first.select_option(label=fy)
        await page.wait_for_timeout(400)
        await q_sel.first.select_option(label=quarter)
        await page.wait_for_timeout(400)
        await p_sel.first.select_option(label=month_name)
        await page.wait_for_timeout(300)

        if await search_btn.count():
            await search_btn.first.click()
        else:
            await page.get_by_role("button", name=re.compile(r"SEARCH", re.I)).first.click()

        await page.wait_for_timeout(2000)
        await _dismiss_modals(page)
        logger.info("Dashboard SEARCH %s → %s / %s / %s", period, fy, quarter, month_name)
        return True
    except Exception as exc:
        logger.warning("Dashboard period select failed for %s: %s", period, exc)
        return False


async def _save_download_bytes(
    content: bytes,
    *,
    gstin: str,
    period: str,
    downloads_dir: Path,
) -> dict | None:
    """Persist ZIP/JSON download bytes and return {b2b: [...]}."""
    out = downloads_dir / f"GSTR1_{gstin}_{period}.json"
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        try:
            payload = json.loads(content.decode("utf-8"))
        except Exception:
            raw = downloads_dir / f"GSTR1_{gstin}_{period}.bin"
            raw.write_bytes(content)
            return None
        out.write_bytes(content)
        extracted = _extract_b2b_payload(payload)
        if extracted is not None:
            return extracted
        if isinstance(payload, dict):
            return {"b2b": payload.get("b2b") or []}
        return None

    for name in zf.namelist():
        if not name.lower().endswith(".json"):
            continue
        raw = zf.read(name)
        out.write_bytes(raw)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            continue
        extracted = _extract_b2b_payload(payload)
        if extracted is not None:
            return extracted
        if isinstance(payload, dict):
            return {"b2b": payload.get("b2b") or []}
    return {"b2b": []}


async def _download_gstr1_via_ui(
    page,
    context,
    *,
    auth_token: str,
    gstin: str,
    username: str,
    period: str,
    downloads_dir: Path,
) -> dict | None:
    """
    User-verified UI path:
      SEARCH → GSTR-1 DOWNLOAD → Generate JSON File to Download
    Then capture browser download, or fall back to offline generate API.
    """
    try:
        dl_btn = page.locator(f"xpath={_XP_GSTR1_DOWNLOAD}")
        if not await dl_btn.count():
            # Text fallback: DOWNLOAD inside a tile mentioning GSTR-1
            dl_btn = page.locator(
                "xpath=//div[contains(., 'GSTR-1') and contains(., 'outward')]"
                "//button[contains(., 'DOWNLOAD')]"
            )
        if not await dl_btn.count():
            logger.warning("GSTR-1 DOWNLOAD button not found for %s", period)
            return None

        await dl_btn.first.click()
        await page.wait_for_timeout(2500)
        await _dismiss_modals(page)

        gen_btn = page.locator(f"xpath={_XP_GENERATE_JSON}")
        if not await gen_btn.count():
            gen_btn = page.get_by_role(
                "button", name=re.compile(r"Generate JSON File to Download", re.I)
            )
        if not await gen_btn.count():
            logger.warning("Generate JSON button not found for %s", period)
            # Return to dashboard for API fallback
            await page.goto(
                "https://return.gst.gov.in/returns/auth/dashboard",
                wait_until="domcontentloaded",
            )
            return None

        # Prefer catching a direct browser download
        try:
            async with page.expect_download(timeout=120000) as dl_info:
                await gen_btn.first.click()
            download = await dl_info.value
            tmp = downloads_dir / f"_tmp_{gstin}_{period}_{download.suggested_filename}"
            await download.save_as(tmp)
            content = tmp.read_bytes()
            tmp.unlink(missing_ok=True)
            result = await _save_download_bytes(
                content, gstin=gstin, period=period, downloads_dir=downloads_dir
            )
            if result is not None:
                logger.info("UI download saved for %s", period)
                await page.goto(
                    "https://return.gst.gov.in/returns/auth/dashboard",
                    wait_until="domcontentloaded",
                )
                return result
        except Exception:
            # Generate may only *start* generation — poll API / wait for link
            logger.info("No immediate browser download for %s — polling generate API", period)

        auth_token = await _get_auth_token(page, context) or auth_token
        result = await _offline_download_period(
            context,
            auth_token=auth_token,
            gstin=gstin,
            username=username,
            period=period,
            downloads_dir=downloads_dir,
            poll_seconds=8,
            max_polls=60,
        )

        # Always return to dashboard for next month
        try:
            await page.goto(
                "https://return.gst.gov.in/returns/auth/dashboard",
                wait_until="domcontentloaded",
            )
            await page.wait_for_timeout(1000)
        except Exception:
            pass
        return result
    except Exception as exc:
        logger.warning("UI GSTR-1 download failed for %s: %s", period, exc)
        try:
            await page.goto(
                "https://return.gst.gov.in/returns/auth/dashboard",
                wait_until="domcontentloaded",
            )
        except Exception:
            pass
        return None


async def _get_auth_token(page, context) -> str:
    token = await page.evaluate(
        """() => sessionStorage.getItem('AuthToken')
            || localStorage.getItem('AuthToken')
            || sessionStorage.getItem('authToken')
            || sessionStorage.getItem('TOKEN')
            || ''"""
    )
    if token:
        return token
    for c in await context.cookies():
        if c["name"].lower() in {"authtoken", "auth_token", "at", "token"}:
            return c["value"]
    return ""


async def _wait_until_logged_in(page, timeout_ms: int = 300000) -> None:
    """Wait while user solves CAPTCHA and clicks Login (no terminal Enter needed)."""
    deadline = time.time() + (timeout_ms / 1000)
    while time.time() < deadline:
        url = page.url.lower()
        if "accessdenied" in url or "/error/" in url:
            await page.wait_for_timeout(1500)
            continue
        if "fowelcome" in url or "/returns/auth/dashboard" in url:
            return
        if "return.gst.gov.in" in url and "login" not in url:
            return
        await page.wait_for_timeout(1500)
    raise RuntimeError("Timed out waiting for GST login (CAPTCHA / Login click)")


async def _ensure_session(page, context) -> str:
    """If the visible page hit Access Denied, wait for user to re-login; refresh AuthToken."""
    url = page.url.lower()
    if "accessdenied" in url or (url.endswith("/login") or "/services/login" in url):
        print(
            "\n⚠ GST session expired (Access Denied).\n"
            "  In the browser: Login → solve CAPTCHA → RETURN DASHBOARD.\n"
            "  Waiting up to 5 minutes…\n"
        )
        await _wait_until_logged_in(page, timeout_ms=300000)
        try:
            await page.goto(
                "https://return.gst.gov.in/returns/auth/dashboard",
                wait_until="domcontentloaded",
            )
            await page.wait_for_timeout(2000)
        except Exception:
            pass
    return await _get_auth_token(page, context)


async def _request_json(context, url: str, headers: dict) -> tuple[int, object | None, str]:
    try:
        resp = await context.request.get(url, headers=headers, timeout=60000)
        status = resp.status
        text = await resp.text()
        try:
            data = json.loads(text) if text else None
        except json.JSONDecodeError:
            data = None
        return status, data, text[:300]
    except Exception as exc:
        return 0, None, str(exc)


async def _fetch_b2b_via_api(
    context,
    *,
    auth_token: str,
    gstin: str,
    username: str,
    period: str,
) -> dict | None:
    # Set filing context
    role_url = f"https://return.gst.gov.in/returns/auth/api/rolestatus?rtn_prd={period}"
    await _request_json(
        context,
        role_url,
        _api_headers(
            auth_token,
            gstin,
            username,
            period,
            "https://return.gst.gov.in/returns/auth/dashboard",
        ),
    )

    headers = _api_headers(
        auth_token,
        gstin,
        username,
        period,
        "https://return.gst.gov.in/returns/auth/gstr1",
    )
    candidates = [
        f"https://return.gst.gov.in/returns/auth/api/gstr1/b2b?rtn_prd={period}",
        f"https://return.gst.gov.in/returns/auth/api/gstr1/b2b?gstin={gstin}&ret_period={period}",
        f"https://return.gst.gov.in/returns/auth/api/gstr1/b2b",
        f"https://return.gst.gov.in/returns/auth/api/gstr1?action=B2B&rtn_prd={period}",
    ]

    for url in candidates:
        status, data, snippet = await _request_json(context, url, headers)
        payload = _extract_b2b_payload(data)
        if payload is not None:
            return payload
        logger.debug("probe %s → HTTP %s %s", url, status, snippet[:120])
    return None


async def _offline_download_period(
    context,
    *,
    auth_token: str,
    gstin: str,
    username: str,
    period: str,
    downloads_dir: Path,
    poll_seconds: int = 3,
    max_polls: int = 40,
) -> dict | None:
    """
    Offline JSON generate API.

    Cap wait ~2 min (not the portal's "up to 20 minutes" marketing text).
    Fail fast on dead session (non-json / HTTP errors) so we re-login instead
    of burning 15+ minutes per month.
    """
    headers = _api_headers(
        auth_token,
        gstin,
        username,
        period,
        "https://return.gst.gov.in/returns/auth/gstr/offlinedownload",
    )
    await _request_json(
        context,
        f"https://return.gst.gov.in/returns/auth/api/rolestatus?rtn_prd={period}",
        _api_headers(
            auth_token,
            gstin,
            username,
            period,
            "https://return.gst.gov.in/returns/auth/dashboard",
        ),
    )

    gen_url = (
        "https://return.gst.gov.in/returns/auth/api/offline/download/generate"
        f"?flag=0&rtn_prd={period}&rtn_typ=GSTR1"
    )

    async def _parse_generate(data) -> tuple[str | None, str]:
        """Return (download_url_or_none, status_message)."""
        if not isinstance(data, dict):
            return None, "non-json"
        if "fp" in data or "b2b" in data or "gstin" in data:
            return "__INLINE__", "inline-json"
        status_val = data.get("status")
        inner = data.get("data") if isinstance(data.get("data"), dict) else {}
        raw_msg = inner.get("msg") or inner.get("message") or data.get("message") or data.get("error")
        if isinstance(raw_msg, dict):
            msg = str(raw_msg.get("message") or raw_msg.get("msg") or raw_msg)
        else:
            msg = str(raw_msg or "")
        ready = str(status_val) == "1" or status_val is True
        if ready:
            urls = inner.get("url") or data.get("url") or []
            if isinstance(urls, str):
                urls = [urls]
            if urls:
                return str(urls[0]), msg or "ready"
            return None, msg or "processing"
        low = msg.lower()
        err = str(inner.get("errorCode") or "")
        if err in {"RTN_24_1_3B"}:
            return None, msg or "generation-in-progress"
        if any(
            x in low
            for x in (
                "not filed",
                "not available",
                "no record",
                "no data",
                "does not exist",
            )
        ):
            return "__EMPTY__", msg
        return None, msg or f"status={status_val}"

    async def _download_zip(download_url: str) -> dict | None:
        resp = await context.request.get(download_url, headers=headers, timeout=60000)
        if resp.status == 410:
            logger.warning("download URL expired (410) for %s — will regenerate", period)
            return None
        if resp.status != 200:
            logger.warning("download HTTP %s for %s", resp.status, period)
            return None
        content = await resp.body()
        return await _save_download_bytes(
            content, gstin=gstin, period=period, downloads_dir=downloads_dir
        )

    bad_streak = 0
    for cycle in range(2):
        status, data, snippet = await _request_json(context, gen_url, headers)
        logger.info("offline generate %s → HTTP %s (cycle %s)", period, status, cycle + 1)
        if status != 200 or data is None:
            bad_streak += 1
            logger.warning("generate failed %s: %s", period, snippet[:120])
            if bad_streak >= 3:
                return None
            continue

        url, msg = await _parse_generate(data)
        if url == "__INLINE__" and isinstance(data, dict):
            out = downloads_dir / f"GSTR1_{gstin}_{period}.json"
            out.write_text(json.dumps(data, indent=2), encoding="utf-8")
            return {"b2b": data.get("b2b") or []}
        if url == "__EMPTY__":
            logger.info("offline %s unavailable: %s", period, msg)
            out = downloads_dir / f"GSTR1_{gstin}_{period}.json"
            out.write_text(
                json.dumps({"gstin": gstin, "fp": period, "b2b": []}, indent=2),
                encoding="utf-8",
            )
            return {"b2b": []}

        for attempt in range(max_polls):
            if url and url not in {"__INLINE__", "__EMPTY__"}:
                result = await _download_zip(url)
                if result is not None:
                    return result
                break  # regenerate

            await asyncio.sleep(poll_seconds)
            status, data, snippet = await _request_json(context, gen_url, headers)
            if status != 200 or data is None:
                bad_streak += 1
                logger.warning(
                    "offline %s poll bad (%s/%s): HTTP %s %s",
                    period,
                    bad_streak,
                    3,
                    status,
                    (snippet or "")[:80],
                )
                if bad_streak >= 3:
                    logger.error(
                        "Session looks dead for %s — aborting this month early",
                        period,
                    )
                    return None
                continue

            bad_streak = 0
            url, msg = await _parse_generate(data)
            if attempt % 5 == 0 or (url and url not in {"__INLINE__", "__EMPTY__"}):
                logger.info(
                    "offline %s poll %s/%s: %s",
                    period,
                    attempt + 1,
                    max_polls,
                    (msg or "")[:80],
                )
            if url == "__INLINE__" and isinstance(data, dict):
                out = downloads_dir / f"GSTR1_{gstin}_{period}.json"
                out.write_text(json.dumps(data, indent=2), encoding="utf-8")
                return {"b2b": data.get("b2b") or []}
            if url == "__EMPTY__":
                out = downloads_dir / f"GSTR1_{gstin}_{period}.json"
                out.write_text(
                    json.dumps({"gstin": gstin, "fp": period, "b2b": []}, indent=2),
                    encoding="utf-8",
                )
                return {"b2b": []}
        else:
            continue

    logger.warning("offline download not ready for %s within ~%ss", period, poll_seconds * max_polls)
    return None


async def fetch_gstr1_b2b_range_async(
    *,
    username: str,
    password: str,
    gstin: str,
    start_period: str,
    end_period: str,
    downloads_dir: Path,
    headless: bool = False,
    request_delay_sec: float = 0.6,
    method: str = "offline",
) -> Path:
    from playwright.async_api import async_playwright

    downloads_dir.mkdir(parents=True, exist_ok=True)
    periods = generate_periods(start_period, end_period)
    # Newest first — more useful for gap check; resume skips disk hits either way
    periods = list(reversed(periods))
    combined: dict[str, dict] = {}
    ok = empty = failed = 0
    discovered_urls: list[str] = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=headless,
            args=["--start-maximized", "--disable-blink-features=AutomationControlled"],
        )
        context = await browser.new_context(
            accept_downloads=True,
            viewport={"width": 1440, "height": 900},
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
            ),
        )

        # Sniff API URLs while we navigate
        def on_response(response):
            url = response.url
            if "/api/" in url and ("gstr1" in url.lower() or "offline" in url.lower() or "b2b" in url.lower()):
                if url not in discovered_urls:
                    discovered_urls.append(url)
                    logger.info("sniffed API: %s [%s]", url, response.status)

        context.on("response", on_response)
        page = await context.new_page()

        logger.info("Logging into GST portal to fetch GSTR-1…")
        await page.goto(
            "https://services.gst.gov.in/services/login",
            wait_until="domcontentloaded",
            timeout=120000,
        )
        await page.wait_for_timeout(1500)

        for sel in ["#username", 'input[name="username"]']:
            if await page.locator(sel).count():
                await page.fill(sel, username)
                break
        for sel in ["#user_pass", "#password", 'input[type="password"]']:
            if await page.locator(sel).count():
                await page.fill(sel, password)
                break

        print(
            "\n⚠ Solve the CAPTCHA in the Chromium window and click LOGIN.\n"
            "   (No need to press Enter here — waiting for welcome/dashboard…)\n"
        )
        # If CAPTCHA already filled, try submit once; otherwise user clicks Login
        try:
            captcha = page.locator("#captcha, input[name='captcha']")
            if await captcha.count():
                val = await captcha.first.input_value()
                if val and len(val.strip()) >= 4 and "login" in page.url.lower():
                    for sel in ['button[type="submit"]', "#login"]:
                        if await page.locator(sel).count():
                            await page.locator(sel).first.click()
                            break
        except Exception:
            pass

        try:
            await _wait_until_logged_in(page, timeout_ms=300000)
        except Exception:
            await browser.close()
            raise RuntimeError("Login failed — check CAPTCHA/credentials")

        await _goto_returns_dashboard(page)
        auth_token = await _get_auth_token(page, context)

        if "accessdenied" in page.url.lower() or not auth_token:
            print(
                "\n⚠ Session invalid (Access Denied).\n"
                "  Click LOGIN → solve CAPTCHA → wait for welcome/dashboard.\n"
            )
            await _wait_until_logged_in(page, timeout_ms=300000)
            await _goto_returns_dashboard(page)
            auth_token = await _get_auth_token(page, context)

        logger.info(
            "Session ready. AuthToken=%s url=%s",
            (auth_token[:12] + "…") if auth_token else "MISSING",
            page.url,
        )
        if not auth_token or "accessdenied" in page.url.lower():
            await browser.close()
            raise RuntimeError("AuthToken missing / Access Denied after login")

        # Stay on returns dashboard — do NOT navigate to offlinedownload page
        # (that often redirects to services.gst.gov.in Access Denied).
        # Offline generate API works via context.request with AuthToken alone.

        # Probe first recent period with API (optional fast path)
        probe = periods[-2] if len(periods) > 1 else periods[0]
        probe_data = await _fetch_b2b_via_api(
            context,
            auth_token=auth_token,
            gstin=gstin,
            username=username,
            period=probe,
        )
        use_offline = method == "offline" or probe_data is None
        if probe_data is not None and method != "offline":
            logger.info("Direct B2B API works for probe period %s", probe)
            use_offline = False
        else:
            logger.info("Using offline JSON download API (browser stays on dashboard)")
            use_offline = True

        print(
            f"\nFetching GSTR-1 for {len(periods)} periods "
            f"via {'OFFLINE DOWNLOAD API' if use_offline else 'B2B API'}…\n"
            f"(Leave the browser on Returns Dashboard — do not close it)\n"
            f"(Already-downloaded months in downloads/ are skipped)\n"
        )

        for i, period in enumerate(periods, 1):
            out = downloads_dir / f"GSTR1_{gstin}_{period}.json"
            try:
                # Resume: skip months already downloaded (incl. nil returns with fp/gstin)
                if out.exists() and out.stat().st_size > 10:
                    try:
                        disk = json.loads(out.read_text(encoding="utf-8"))
                        if isinstance(disk, dict) and (
                            "b2b" in disk or "fp" in disk or "gstin" in disk
                        ):
                            b2b = disk.get("b2b") or []
                            combined[period] = {
                                "b2b": b2b,
                                **{k: v for k, v in disk.items() if k != "b2b"},
                            }
                            if b2b:
                                ok += 1
                            else:
                                empty += 1
                            logger.info(
                                "[%s/%s] %s — resumed from disk (%s invoices)",
                                i,
                                len(periods),
                                period,
                                sum(len(p.get("inv") or []) for p in b2b),
                            )
                            continue
                    except Exception:
                        pass

                # Refresh token if session page died
                auth_token = await _ensure_session(page, context) or auth_token

                # Drive FY / Quarter / Period / SEARCH so dashboard matches the month
                # Do NOT click GSTR-1 DOWNLOAD — offlinedownload page often → Access Denied.
                await _select_period_on_dashboard(page, period)
                auth_token = await _get_auth_token(page, context) or auth_token

                data = None
                # Try fast B2B API first (seconds); offline generate only if needed
                data = await _fetch_b2b_via_api(
                    context,
                    auth_token=auth_token,
                    gstin=gstin,
                    username=username,
                    period=period,
                )
                if data is None and use_offline:
                    data = await _offline_download_period(
                        context,
                        auth_token=auth_token,
                        gstin=gstin,
                        username=username,
                        period=period,
                        downloads_dir=downloads_dir,
                    )
                elif data is not None and not (
                    downloads_dir / f"GSTR1_{gstin}_{period}.json"
                ).exists():
                    (downloads_dir / f"GSTR1_{gstin}_{period}.json").write_text(
                        json.dumps({"gstin": gstin, "fp": period, **data}, indent=2),
                        encoding="utf-8",
                    )

                if data is None:
                    failed += 1
                    logger.warning("[%s/%s] %s — no data (will retry on resume)", i, len(periods), period)
                    # Prompt re-login if page looks dead
                    auth_token = await _ensure_session(page, context) or auth_token
                else:
                    # Always persist full payload if offline wrote a richer file
                    if out.exists():
                        try:
                            disk = json.loads(out.read_text(encoding="utf-8"))
                            if isinstance(disk, dict) and (
                                disk.get("b2b") or "fp" in disk or "gstin" in disk
                            ):
                                data = {
                                    "b2b": disk.get("b2b") or data.get("b2b") or []
                                }
                                # keep other sections for audit
                                for k, v in disk.items():
                                    if k not in data:
                                        data[k] = v
                        except Exception:
                            pass
                    combined[period] = data
                    if not out.exists():
                        out.write_text(json.dumps(data, indent=2), encoding="utf-8")
                    b2b = data.get("b2b") or []
                    if b2b:
                        ok += 1
                        inv_count = sum(len(p.get("inv") or []) for p in b2b)
                        logger.info(
                            "[%s/%s] %s — %s parties / %s invoices",
                            i,
                            len(periods),
                            period,
                            len(b2b),
                            inv_count,
                        )
                    else:
                        empty += 1
                        logger.info(
                            "[%s/%s] %s — empty B2B (nil/summary return OK)",
                            i,
                            len(periods),
                            period,
                        )
            except Exception as exc:
                failed += 1
                logger.error("[%s/%s] %s — %s", i, len(periods), period, exc)

            await asyncio.sleep(request_delay_sec)

            # Lightweight progress for external monitors
            progress = {
                "i": i,
                "total": len(periods),
                "period": period,
                "ok": ok,
                "empty": empty,
                "failed": failed,
            }
            (downloads_dir / "fetch_progress.json").write_text(
                json.dumps(progress), encoding="utf-8"
            )

        if discovered_urls:
            (downloads_dir / "discovered_apis.json").write_text(
                json.dumps(discovered_urls, indent=2), encoding="utf-8"
            )

        await browser.close()

    combined_path = downloads_dir / "gstr1_b2b_all.json"
    combined_path.write_text(json.dumps(combined, indent=2), encoding="utf-8")
    logger.info(
        "GSTR-1 fetch done. with_data=%s empty=%s failed=%s → %s",
        ok,
        empty,
        failed,
        combined_path,
    )
    print(
        f"\nGSTR-1 fetch summary: {ok} with data, {empty} empty, {failed} failed\n"
        f"Saved: {combined_path}\n"
    )
    if ok == 0 and failed == len(periods):
        raise RuntimeError(
            "All GSTR-1 period fetches failed. "
            "If you saw Access Denied, re-login in the browser and re-run "
            "(already downloaded months are skipped)."
        )
    return combined_path


def fetch_gstr1_b2b_range(**kwargs) -> Path:
    return asyncio.run(fetch_gstr1_b2b_range_async(**kwargs))


def run_gstr1_verify_fetch(**kwargs) -> Path:
    # Default to offline download API (works with portal AuthToken)
    kwargs.setdefault("method", "offline")
    return fetch_gstr1_b2b_range(**kwargs)


def run_portal_fetch(**kwargs) -> list[Path]:
    path = run_gstr1_verify_fetch(**kwargs)
    return [path]
